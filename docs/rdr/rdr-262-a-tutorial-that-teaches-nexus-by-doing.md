---
title: "A tutorial that teaches nexus by doing: a paste prompt and /conexus:tutorial"
id: RDR-262
type: Feature
status: accepted
priority: medium
author: Hal Hildebrand
reviewed-by: self
created: 2026-12-02
accepted_date: 2026-12-03
related_issues: [nexus-c3y18]
---

# RDR-262: A tutorial that teaches nexus by doing

> Revise during planning; lock at implementation.
> If wrong, abandon code and iterate RDR.
> Prose: see REGISTER.md beside this template. Write for a smart reader who
> may not know the jargon; define terms on first use; simplified, never
> simplistic.

Terms. **Nexus** is this project: a store of searchable project knowledge and
shared memory for AI agents, used from Claude Code. **nx** is its command-line
program. **Claude Code** is Anthropic's coding assistant that runs in a
terminal; a **session** is one running conversation with it. A **plugin** is a
package of instructions and tools that Claude Code loads into every session;
**conexus** is the plugin this repository ships, installed from a release tag,
so a change reaches users only at the next conexus release. A **skill** is one
markdown file in a plugin (`skills/<name>/SKILL.md`) that tells Claude how to
handle one kind of situation; Claude loads it when the situation arises, or
the user starts it by name as `/conexus:<name>`. The **MCP server** is the
nexus process that gives Claude its tools (`memory_put`, `search`,
`mailbox_send` and the rest). A **hook** is a script Claude Code runs at a
fixed moment, such as session start or each prompt.

Nexus keeps data in three **tiers**, named by how long the data lives.
**T1** (scratch) lives for one session and is shared by every helper the
session starts. **T2** (memory) is a set of titled notes filed under a
project name; it lasts until deleted. **T3** (knowledge) is the permanent
store that Claude searches by meaning, organised in **collections**.

A **subagent** is a second Claude instance a session starts through the Agent
tool to do one job, such as a review; a **T1 brief** is the note a session
writes to T1 before it starts a subagent, so the subagent reads its task and
context from there. The **tuple space** is a set of small records in the
nexus engine's database where sessions leave records for each other and take
them; a **mailbox** is the part of it that holds messages addressed to one
session. The **channel** is a Claude Code feature, started by a launch flag,
that pushes a message into an idle session the moment it arrives; without it,
the **drain hook** shows waiting mail at the session's next prompt. The
**threads board** is a T2 project named `threads` where each session keeps one
entry listing its open work; an **ask** is a structured question in such an
entry that only the user can answer, read and answered with `nx ask`.

A **worktree** (git's linked worktree) is a second working directory of the
same repository, so two sessions or agents can change files without touching
each other's; the **primary checkout** is the repository's original working
directory. **subagent_git** is a conexus setting that decides how much git a
subagent may run (`"seatbelt"`, `"target"` or `"strict"`). **Ship when** is
the line in a reviewer's brief that states the bar the work must clear. A
**bead** is an issue in this project's tracker (`bd`). An **eval** is a test
case run by `claude plugin eval` that checks whether a skill fires and what it
produces. The **context budget** is the check that sums the bytes of every
plugin markdown file a model may load (RDR-258 Phase 3).

An **RDR** (research-design-review document) is a design record like this
one; RDRs are numbered (RDR-258 is another). **Sam** is the person whose
decisions this RDR defers to: "The releaser is Sam" (`docs/contributing.md:307`), and decisions such as a
fork-PR approval are his ("the click is Sam's", `AGENTS.md:103`). **The course** is a separate two-hour live
course on nexus, planned outside this repository. Nexus runs in one of three
**storage modes** (`docs/privacy-policy.md:52-60`): **local default**, where
nothing leaves the machine; **local keyed**, where a **Voyage key** (a
credential for Voyage AI's embedding service) makes the local service send
chunk text to Voyage; and **managed cloud**, where data goes to a hosted
service. The **MVV** is the Minimum Viable Validation: a hand test of lesson
1 and the paste prompt on a clean account, the smallest test that shows the
design's first step works (the other lessons get their own recorded hand
run). In tests, the **Click tree** is the nested set of
`nx` commands the CLI library Click builds; the **lint bucket** is the group of
fast static tests run as `-m lint`; a **non-vacuity count** is an assertion
that a scan examined at least some minimum number of items, so a scan over
nothing cannot pass; a **stand-in** is a recorded fake of an MCP tool that an
eval uses instead of the real server, and a **stub `nx`** is a fake `nx`
program that logs its calls.

## Problem Statement

A new nexus user can install it and run a first search, and then has nowhere
to go. The habits that make nexus pay off (agents that share a brief, a second
session that sends mail, the threads board and asks, the guardrails on
subagent git, a review with a stated bar) are explained on the website or in
maintainer text, but nothing lets a user practise them (Gap 2). Nothing on the
user's machine teaches them, there is no
place to try them without touching real work, and a learner who stops
half-way has no way to pick up where they left off.

### Enumerated gaps to close

#### Gap 1: No path from installed to working well

The install guide ends at a working CLI and plugin, and the getting-started
page (`web/getting-started.html`) takes the user through indexing, search,
notes, research, RDRs, the session handoff and upkeep (262-research-2). Then it
stops. The step from "I can search" to "I run agents, sessions and reviews the
way nexus is built for" is explained on two other pages of the site, but
nothing lets a user do those steps, check the result, undo it and pick up
later (Gap 2).

#### Gap 2: The working-well topics are explained but cannot be practised

The site explains most of them. `web/how-agents-ship.html` covers worktrees,
the threads board, the "Ship when" line ("both reviewers judge the change
against that line") and `nx ask answer`; `web/coordination.html` covers
`mailbox_send`, `tuple_in`, the channel, and the drain hook that "still
delivers the message at your next prompt". Two topics have no user page: the
T1 brief for subagents (the how-agents-ship page never names T1 or scratch)
is explained only in maintainer text (`docs/agents/t1-sub-agent-contract.md`,
262-research-3), and subagent git modes and settings precedence only in
`docs/settings.md`. What no page offers is practice: a place to do each step,
a check that says whether it worked, an undo, and a record of where the
learner stopped. Each lesson states, in its Deeper section, what it adds over
the page it links.

#### Gap 3: The docs are not on the user's machine

The installed package carries `src/nexus` only; documentation lives on the
website and in the GitHub repository (262-research-1; `pyproject.toml:279-280`,
`docs/README.md:5-7`). A lesson that Claude runs in the user's session cannot
open `docs/*.md`. Whatever teaches has to ship in the plugin, which is on the
machine, and point to the website for depth.

#### Gap 4: A learner has no safe place to try things and no way to clean up

Trying memory, knowledge, mail or the board means writing into the stores a
user's real projects use. Nothing names a sandbox, and nothing lists what a
trial created so it can be removed. Some records cannot be removed at all:
mailbox rows have no delete and expire after their retention (seven days for a
mailbox), and mail to an ended session is still stored (262-research-6). A
lesson that sends mail carelessly leaves rows the learner cannot clear. Some
commands write in places the learner did not name: `nx ask answer` writes an
answer record and posts a mail row to the asking entry's identity, or to its
session when the entry has no `identity:` line ("`to = ask.identity or
ask.session_id`", `ask.py:983`, `:1015-1026`), and `nx index repo` registers
the repository in the catalog ("catalog-backed registry adapter",
`index.py:236-243`) (262-research-14, -15, -18).

#### Gap 5: No resumable progress

The plugin's multi-step flows that resume (`/conexus:setup` through
`setup_status`, the RDR preamble scripts, the asks skill) keep their own
state, and none of them records a learner's place (262-research-10). A
tutorial spread over several sittings, some of which need a second session or
a restart, has to remember which lessons are done and what each one created.

#### Gap 6: A second teacher can drift from the first

If the tutorial re-teaches what the website teaches, the two copies drift, and
a user meets two versions of one command. If it names a command or tool that a
later release renames, it teaches a command that fails. The tutorial must add
topics without duplicating the website, and a test must catch a lesson that
names something that no longer exists.

## Relationship to Prior RDRs

Searched the RDR index for: onboarding, first run, banner, setup, getting
started, tutorial, asks, threads board, settings, identity, context budget.
No earlier RDR proposes a tutorial.

| Prior RDR | Relationship | What it means for this one |
| --- | --- | --- |
| RDR-126 (closed), section 3 | Origin of a retired approach | It shipped a first-run banner. The banner was deleted outright under nexus-37jha (`src/nexus/mcp/_first_run.py:15-26`), and re-creating one is called a new capability. This RDR adds no banner and no auto-start (D8; 262-research-8). |
| RDR-144 (closed), RDR-174 (closed) | Adjacent, finished | Guided install through `nx init` and the service lifecycle. The tutorial starts after install and never runs an install step itself. |
| RDR-228 (closed) | Precedent | The plugin installs the CLI through `/conexus:setup`, which asks one question before anything is installed (Decisions 1, 2 and 4, `rdr-228-plugin-installs-the-cli.md:1308-1315`), and a cloud token never passes through the conversation (Decision 3). The paste prompt hands off to `/conexus:setup` and adds no install text of its own, and no lesson asks for a token or key. |
| RDR-245 (closed) | Origin of what lesson 5 teaches | Structured asks on the threads board, read and answered with `nx ask`. Lesson 5 uses that mechanism unchanged. |
| RDR-253 (accepted) | Precedent | Session identity: a board entry is found by its `identity:` line first and its `session:` line otherwise. Lesson 5's board entry carries the `session:` line, which every session has. |
| RDR-259 (closed) | Origin of a binding rule | Plugin text reaches every user unless a setting turns it on, and nexus-only names stay out of plugin text. The lessons are plugin text and obey it. Its rule that project-supplied text is shown with a label naming where it came from is the model for team lessons (lesson 8). |
| RDR-260 (accepted) | Origin of what lesson 6 teaches | The `"target"` mode of `subagent_git`. Lesson 6 shows the three modes and the strictest-wins rule from `docs/settings.md`. |
| RDR-261 (accepted) | Precedent | It cut subagent start-up context and holds plugin text to the context budget. This RDR states its byte cost against the same budget and keeps context small by loading only the lessons the learner reaches. |
| Web getting-started lessons (`web/getting-started.html`) | Precedent and boundary | Seven numbered lessons and an appendix on indexing, search, knowledge, research, RDRs, the handoff and upkeep. One teacher per topic (D1): the tutorial does not repeat them, links to them, and the page gains a "next" link to the tutorial and the paste prompt. |
| A separate live course (two hours, not an RDR) | Related work and boundary | The course owns codebase analysis, search and RDR authoring, each a block of its section plan ("Codebase analysis", "Search, then restart", "RDR, protected"; 262-research-17). "RDR authoring" here means the plan's "RDR, protected" block. The current plan (section-plan-v3) keeps that block "as v2", and v2 says "the RDR for the test repo's open decision is pre-created in the repo as a draft. Each participant has their Claude research it and record one finding ..., then writes their own decision in a sentence. The gate runs once, on the projector" (T2 `nexus_course/section-plan-v2`; 262-research-22). The course repository note says that draft RDR has "Research Findings and Decision left for participants" (T2 `nexus_course/test-repo-parcel-lab`). The tutorial does not teach these topics: lesson 7 links to the RDR material. The course could point to lesson 1 as pre-work (inferred, not read: no course plan read says so). |

## Context

### Background

Sam asked for a way to take a nexus user from setup to working well, and on
2026-12-02 ruled that it be designed as an RDR (T2
`nexus/sam-ruling-tutorial-rdr-2026-12-02`; bead nexus-c3y18). The design
brief recorded eight decisions, D1 to D8, which this RDR carries; where a
fact read during drafting does not fit one of them, Critical Assumptions says
so. The author revised D3, D4 and D6 after gate round 1, on two consults
(262-research-17); each revision is marked below.

The decisions, in one line each:

- D1 Scope: teach working well, not first steps; the website keeps first steps.
- D2 Delivery: one plugin skill, `tutorial`, with a short SKILL.md and one
  lesson file per lesson, read one at a time.
- D3 Paste prompt: about ten lines on the website; no install commands of
  its own. Revised after gate round 1: one copy, on the getting-started
  page, which the conexus README links to.
- D4 Lesson shape: a progress record; `reset` and `cleanup`; mail to the
  learner's own session, claimed back. Revised after gate round 1: the
  sandbox rule as stated in Critical Assumptions replaces "sandbox names
  only"; do, check, then why, then undo and deeper (the real thing first, the
  explanation after).
- D5 The eight lessons (listed under Proposed Solution).
- D6 Drift control: a test that every command and tool a lesson names exists
  (this RDR's earlier "and link" was dropped); lessons pass the
  audience lint and the wording lexicon. Revised
  after gate rounds 1 and 3 under RDR-258 rule (h): the test checks only what
  a learner would hit (a command or tool a lesson names that does not exist,
  a lesson file missing or out of shape), and those checks may fail the
  suite. Size is left to the existing context budget, and no link scan is
  added until a dead lesson link actually happens (Briefly Rejected).
- D7 Evals: one that loads the skill, one that stays silent, one that
  completes lesson 1.
- D8 Never: no first-run banner or auto-start, no token or key in chat,
  telemetry untouched, no rewrite of the website lessons beyond a link and the
  paste prompt.

### Technical Environment

- conexus plugin skills live at `conexus/skills/<name>/SKILL.md`; a skill may
  keep more files in its directory and tell Claude to read one when needed,
  as `writing-nx-skills` does with `promotion.md`. Plugin markdown names a
  plugin file as `${CLAUDE_PLUGIN_ROOT}/...` (braced); Claude Code substitutes
  only the braced form (`tests/test_plugin_markdown_paths_lint.py` docstring).
- Skill frontmatter has `name`, `description` (starting "Use when") and
  `effort`; a skill that dispatches an agent at any point carries the
  agent-delegating sections (`conexus/skills/writing-nx-skills/SKILL.md`,
  "Skill Types").
- The context budget: `scripts/context_budgets.py` and
  `tests/fixtures/context-budgets.txt` (figures under Key Discoveries).
- Plugin changes on `develop` are inert until a release and are listed in
  `conexus/PENDING_RELEASE.md`, which `tests/test_plugin_release_drift_ledger.py`
  enforces.
- Evals: `conexus/evals/`, run by `claude plugin eval`; plugin MCP servers run
  only as stand-ins in a case's `mocks/` directory, and a case's project is
  built by its `fixture.sh` (`conexus/evals/README.md`).

## Research Findings

### Investigation

Sources: a read of `web/getting-started.html` and the other `web/` pages,
`docs/README.md`, `AGENTS.md`, `docs/settings.md`, `docs/tuple-space.md`,
`docs/privacy-policy.md`, `conexus/commands/setup.md`, `conexus/README.md`,
`conexus/skills/writing-nx-skills/SKILL.md`, `conexus/skills/asks/SKILL.md`,
`conexus/evals/README.md`, `conexus/PENDING_RELEASE.md`,
`scripts/context_budgets.py`, `tests/fixtures/context-budgets.txt`, the lint
tests named below, `src/nexus/commands/{ask,memory,scratch,store,collection,settings_cmd}.py`,
`src/nexus/mcp/_first_run.py` and `pyproject.toml`, all in the
`baton-tutorial` worktree at `4b1a58fadb`. Findings are recorded in T2
`nexus_rdr/262-research-1` to `-23` (14 to 23 added in the fix rounds after
gate rounds 1, 2 and 3 and the residual fix check; 19 corrects 18's `settings_cmd.py` line and
supersedes 14's `repos.json` write attribution); the files cited in this RDR were re-read from the working
tree while drafting and in each fix round.

#### Dependency Source Verification

| Dependency | Source Searched? | Key Findings |
| --- | --- | --- |
| `scripts/context_budgets.py` | Yes | Counts every git-tracked `.md` matched by `<plugin>/skills/**.md` (and agents, commands, resources) at any depth (`KINDS`, line 49; `measure`, lines 83-87). The fixture already lists `conexus/skills/nexus/reference.md` and `writing-nx-skills/promotion.md`, files beside a SKILL.md. Lesson files count. |
| `nx ask` (`src/nexus/commands/ask.py`) | Yes | Reads the board from T2 project `threads`, a constant (`THREADS_PROJECT`, line 47); writes answer records to T2 project `asks` (`ASKS_PROJECT`, line 48). Neither can be pointed at a sandbox project. |
| `nx memory delete`, `nx scratch delete/clear`, `nx store delete`, `nx collection delete` | Yes | `memory.py:302`, `scratch.py:285` and `:307`, `store.py:739`, `collection.py:566` (262-research-6). |
| `nx settings show` | Yes | "prints what applies in the directory you are in, and where each value came from" (`docs/settings.md:5`; `settings_cmd.py:88`). |
| Mailbox and push delivery | Docs | `docs/tuple-space.md:157` (mailbox retention 7 days), `:337-347` (the channel needs a launch flag; the dialog-free form needs a managed-settings allowlist), `:360` (the drain hook claims waiting mail on every prompt), `:382` (mail to an ended session is stored until it expires). |
| Claude Code plugin path substitution | Lint docstring | Braced `${CLAUDE_PLUGIN_ROOT}` is substituted in plugin markdown; not re-tested here. |
| `claude plugin eval` stand-ins | README | MCP servers run only as stand-ins; outcome cases need `--scaffold`; `--allow-tools Bash` needs a sandbox backend (`conexus/evals/README.md`). |

### Key Discoveries

- **✅ Verified** (source search) — Docs do not ship with the installed
  package: the wheel packages `src/nexus` only, and user docs live at the
  website (`docs/README.md:5-7`). A lesson cannot read `docs/` on a user's
  machine, so lesson text must live in plugin files and link to the site.
  *Source: T2 `nexus_rdr/262-research-1`.*
- **✅ Verified** (source search) — `web/getting-started.html` is an existing
  in-Claude-Code tutorial on indexing, search, scratch, memory, knowledge, the
  catalog, research, the topic map, RDRs, the handoff, health, backup and
  update. It does not teach agents with a T1 brief, a second session and
  mail, the threads board, asks, guardrails or review discipline. Correction
  found while drafting: the finding and `docs/README.md:6` call it twelve
  lessons; the page has seven numbered lessons and an appendix (eight
  `class="lesson"` sections), with the twelve topics as sub-sections.
  *Source: T2 `nexus_rdr/262-research-2`.*
- **✅ Verified** (source search) — The threads board, asks, the T1 dispatch
  brief and worktree practice are written up for maintainers
  (`AGENTS.md:135`, `docs/agents/threads-board.md`,
  `docs/agents/t1-sub-agent-contract.md`, `docs/agents/worktrees.md`);
  `docs/settings.md` is the one user doc on subagent_git modes and settings
  precedence. *Source: T2 `nexus_rdr/262-research-3`.* Correction after gate
  round 1: the user site also explains the board, asks, worktrees and review
  (`web/how-agents-ship.html`) and mail and the channel
  (`web/coordination.html`); only the T1 brief and subagent_git lack a user
  page (Gap 2).
- **✅ Verified** (source search) — Plugin text reaches every user
  (`AGENTS.md:84`, `docs/agents/plugin-audiences.md`): no nexus-only ids,
  branches, hosts or person names. Module-level text constants and hook
  registrations are declared in `tests/plugin-audience.yaml`.
  `tests/test_user_wording_lexicon.py` scans the frontmatter description of
  every skill, agent and command, and its
  `test_no_skill_file_names_an_internal_id_or_person` scans "every line of
  every file under the skills directory" through `rglob("*")`
  (`:502-523`), so lesson files are scanned already. *Source: T2
  `nexus_rdr/262-research-4`; corrected by `262-research-16`.*
- **✅ Verified** (source search) — Context budget:
  `tests/fixtures/context-budgets.txt` sets an alarm of 850,000 bytes on the
  total; its 88 entries sum to 746,544 bytes, leaving 103,456 bytes below the
  alarm. A new context file fails `scripts/context_budgets.py` unless it is
  recorded with `update-exceptions --allow-raise` and a reason in the commit
  message. These are the budget figures; later sections cite them.
  *Source: T2 `nexus_rdr/262-research-5`; re-summed while drafting.*
- **✅ Verified** (source search) — Cleanup routes exist for T1, T2 and T3:
  `nx memory delete`, `nx store delete`, `nx collection delete` (which cannot
  be undone) and `nx scratch delete` or `clear`. Mailbox and other tuple rows
  have no delete and expire by retention, and mail to a session id that does
  not exist is still stored. *Source: T2 `nexus_rdr/262-research-6`.*
- **✅ Verified** (source search) — Three storage modes
  (`docs/privacy-policy.md:52-60`): in local default "Nothing leaves the
  machine"; in local keyed "The local service sends your chunk text and query
  strings to Voyage AI's API", which also costs money on the learner's Voyage
  account (inferred, not read), though only for Voyage-family collections:
  "collections embedded with bge-768 stay on the machine" (`:56`); in managed cloud "Your data leaves your
  machine for whoever hosts the service", and T2 too is served from "the
  operator's server" (`:43`). The cloud token is never asked for in chat
  (`conexus/commands/setup.md`, RDR-228); telemetry is off by default and a
  repository setting cannot turn it on (`docs/settings.md:126`, RDR-259).
  *Source: T2 `nexus_rdr/262-research-7`, `262-research-19`; the bge-768
  quote, `262-research-20`.*
- **✅ Verified** (source search) — No first-run banner exists (RDR-126
  section 3 retired under nexus-37jha, `src/nexus/mcp/_first_run.py:15-26`),
  and setup asks one question, not a sequence (RDR-228 Decisions). The install
  entry point is `/conexus:setup`, which resumes through `setup_status`.
  *Source: T2 `nexus_rdr/262-research-8`.*
- **✅ Verified** (source search) — Push delivery to a second session needs
  Claude Code started with the channel flag, and the dialog-free form needs an
  allowlist entry in a managed-settings file (`docs/tuple-space.md:337-347`).
  Without it, mail arrives at the next prompt through the drain hook
  (`:360`), so a mail lesson must work in both modes.
  *Source: T2 `nexus_rdr/262-research-9`.*
- **✅ Verified** (source search) — Resumable multi-step flows in the plugin
  (`/conexus:setup`, the command-context and RDR preamble scripts, the asks
  skill) keep their own state; none keeps a learner's progress, so the
  tutorial needs its own record. *Source: T2 `nexus_rdr/262-research-10`.*
- **⚠️ Documented** (docs only, fetched) — Two well-used interactive
  tutorials share the patterns this design copies. vimtutor has the learner
  practise on a copy of its file ("If you only read the text, you will forget
  the commands!") in small numbered lessons that each end in a summary.
  rustlings reruns an exercise every time its file is saved and keeps a done or
  pending status per exercise, with a reset. Together: act on a real artifact
  in a sandbox, check after each step, keep progress, keep lessons small.
  *Source: T2 `nexus_rdr/262-research-13` (vim `runtime/tutor/tutor1`;
  rustlings.rust-lang.org/usage), which replaces the from-memory
  `262-research-11`.*

Two facts found while drafting, beyond the recorded findings:

- **✅ Verified** (source search) — `nx ask` reads only T2 project `threads`
  and writes answers only to T2 project `asks` (`ask.py:47-48`). A lesson that
  teaches asks must write one entry on the learner's real board, and its
  answer writes a record in `asks` and posts a mail row to the asking entry's
  identity, or to its session when the entry has no `identity:` line ("`to =
  ask.identity or ask.session_id`", `ask.py:983`, `:1015-1026`;
  262-research-15).
- **✅ Verified** (source search) — No `web/` page covers `subagent_git` or
  the settings files; `web/how-agents-ship.html` covers worktrees, asks and
  review, `web/coordination.html` covers mail between sessions, and the
  getting-started page already links GitHub-hosted docs such as
  `docs/storage-tiers.md` for depth.

### Critical Assumptions

- [x] Lesson files under the skill directory count toward the context budget,
  so the byte cost below is real. — **Status**: Verified: the budget counts
  every tracked `.md` under `skills/` at any depth (Dependency Source
  Verification, first row). A non-`.md` lesson file would escape the count;
  the design forbids that. — **Method**: Source Search
- [x] The website is the depth source for every lesson (D2, D6: "every link
  resolves to a file under web/"). — **Status**: False for one topic: lesson
  6's settings precedence has no `web/` page (the second added fact above).
  Decided by the author while drafting: a lesson's Deeper link resolves to a
  `web/` file or to the GitHub URL of a file under `docs/` that exists in the
  tree, as the getting-started page already links `docs/storage-tiers.md`. No
  new web page: settings depth stays `docs/settings.md` on GitHub, since a
  page would be a second copy of it (Gap 6; the site consult,
  262-research-17). — **Method**: Source Search
- [x] D4's "never the learner's real projects" holds for every lesson. —
  **Status**: False for lessons 1, 5 and 7 as first drafted (gate round 1;
  census of every lesson's writes in 262-research-14 and -15). Lesson 1's
  index fallback would have registered the repository in the catalog
  ("catalog-backed registry adapter", `index.py:236-243`; 262-research-18) and
  made collections. Lesson 7's conexus reviewers must write a T2 gate record
  ("the T2 gate record, which is mandatory", `substantive-critic.md:37`,
  `code-review-expert.md:103`) and are told to `store_put` pattern documents
  and run `bd create`. Lesson 5's `nx ask` reads only `threads` and writes
  only to `asks` (`ask.py:47-48`), and its answer also posts a mail row
  addressed `mailbox/{to}`, where `to = ask.identity or ask.session_id`
  (`ask.py:1015-1026`). Decided by the author: lesson 1 indexes nothing and
  links to the getting-started lessons; lesson 7 starts `general-purpose`
  agents with reviewer briefs that let them write nothing, T1 included, and names the
  conexus reviewer agents for depth; lesson 5 names every write in its Do:
  the board entry `threads/tutorial-board-<session id>`, the answer record in `asks`
  (title `<session id>/<ask id>/<version>`, `console/threads.py:863-874`), and
  the reply mail row to the learner's own session, which the lesson claims
  with `tuple_in` and consumes with `tuple_ack`. Lesson 5 answers through the
  mediator route, which writes no `ask-cli-sender` file: it takes "`sender =
  str(uuid.UUID(s.session().strip()))`" (`ask.py:945`), and only `--via cli`
  calls `s.cli_sender()` (`:935`), the function that writes that file
  (`:181-209`). The rule now reads, and this is its one canonical statement
  (D4, Approach, the SKILL rule list, the Sandbox names Mailbox row,
  Consequences and the Contradiction Check point here or repeat it), **the
  sandbox rule**: the sandbox names are
  T1 entries tagged `tutorial`, T2 projects `tutorial-scratch` and `tutorial`
  (the progress record, titled `progress-<identity id>` or `progress`;
  Progress record), the T3 subject the learner names (default
  `tutorial-scratch`) and the temporary directory. Every write a lesson makes
  is named in its Do and in the progress record's `created:` lines. Outside
  sandbox names, a lesson writes only lesson 5's two records (the board entry
  and the answer record, which its Undo deletes) and the mail rows of lessons
  4 and 5, both in the learner's own mailbox and both claimed with `tuple_in`
  and acknowledged with `tuple_ack` in the lesson's Do (or by the drain hook
  first, which the lesson reports). No lesson changes anything the learner
  wrote. The tutorial reads state beyond its own sandbox records at these
  points, the ones this design names:
  - every start or resume: `nx doctor`, `nx identity show` and the lookup of
    the progress note by exact title in project `tutorial`, the only reads
    before the yes (the loop, steps (b) to (d));
  - `cleanup` and `reset`: the same lookup of the progress note, then the
    things its `created:` lines name;
  - lesson 1: `nx collection list` (the learner's collections) and `nx
    settings show`, which reads the project file in the current checkout and
    the learner's user settings file ("Print both files",
    `settings_cmd.py:92`);
  - lesson 2: `nx collection list` or `nx collection info` for the sandbox
    collection's model; its T1 search, which reads the whole session's T1
    scope, since T1 search takes a query only ("query is required for
    search", `src/nexus/mcp/core.py:8513`; `tags` is "for \"put\"", `:8452`)
    and has no tag filter;
  - lessons 3 and 7: the subagents' own start-up reads, which the injected
    text may ask for: "Before substantive work, read the tiers, widest first:
    T3 ..., T2 ..., T1 scratch with action="search"" (conexus agent text,
    `src/nexus/hooks/subagent_start.py:212-216`) and "When a field is
    missing, recover before you ask: search T3, then T2 memory, then T1
    scratch" (`:227`); which text a `general-purpose` agent receives is
    inferred, not read, and the lessons' briefs tell the agents to read only
    the brief;
  - lessons 4 and 5: `tuple_in` on the learner's own mailbox, which can
    return another message waiting there, since `keys_pattern` pins only
    `to` (`docs/tuple-space.md:157`). The lesson acks only the message it
    sent, recognised by its body (lesson 4) or its `correlation_id` (lesson
    5's reply carries `ask:<id>@<version>`, `ask.py:1015-1026`), and hands any
    other claim back with `tuple_release`, which returns the row "to
    available with its attempt count unchanged and is NOT consumed"
    (`core.py:9605-9612`); it never acks a foreign message;
  - lesson 5: every entry in project `threads` (`nx memory list` and `nx
    memory get`), `nx ask list` and `nx ask show`;
  - lesson 6: `nx settings show` again, in the temporary repository;
  - after lesson 8: the listing of `.nexus/tutorial/*.md` in the learner's
    current repository.
  The Checks of lessons 2 and 3 fetch the tutorial's own T1 entries by the
  ids on their `created: scratch` lines (`scratch` action `get`); lesson 2's
  T1 search is shown only as a demonstration of what search returns, with
  rows not tagged `tutorial` filtered out after. T2 searches are scoped by
  project `tutorial-scratch`, T3 searches by the sandbox collection. In managed-cloud mode T2 is served from the operator's server;
  the managed mint token is "a token bound to one tenant"
  (`docs/configuration.md:50-51`; a self-hosted service uses
  `NX_SERVICE_TOKEN`, a "Bearer token for a self-hosted or static-token
  service", `:49`), and that other learners on the same tenant see the same
  project names is inferred, not read. So the board entry and every
  `tutorial-scratch` title carry the learner's session id
  (`tutorial-board-<session id>`, `<session id>-<title>`), the progress note
  is `progress-<identity id>` when the learner holds a named seat (Progress
  record), and `cleanup` and every Undo delete T2 only by exact title from the
  `created:` lines, never a whole project. Without a seat the note is plain
  `progress`, which learners on one managed-cloud tenant may share; lesson 1
  says so. — **Method**: Source Search
- [ ] Tutorial patterns from vimtutor and rustlings (sandbox, checker,
  persisted progress, small lessons) carry over to a model-run tutorial. —
  **Status**: The patterns themselves are documented (262-research-13); that
  they work when a model runs the lesson is unverified. The Minimum Viable
  Validation tests it directly on lesson 1. — **Method**: Docs Only; MVV
- [ ] A skill can read a sibling file named `${CLAUDE_PLUGIN_ROOT}/skills/tutorial/lessons/<file>.md`
  in an installed plugin. — **Status**: Unverified for this skill; the
  pattern is in use (`writing-nx-skills` reads `promotion.md`). Phase 1 Step 1
  checks it. — **Method**: Source Search; Spike at Step 1
- [ ] `store_put` to the subject `tutorial-scratch` makes a collection whose
  label `nx collection delete` accepts. — **Status**: Unverified: `store_put`
  takes "a bare subject area, never a placeholder or a pre-rendered
  four-segment/model-token name" (`core.py:6404-6405`), so the label it creates
  may differ from the subject (262-research-14). Checked in Phase 1 Step 4
  before lesson 2's Undo is written. The spike settles the label form only;
  the collection's embedding family is read at run time from `nx collection
  list` ("MODEL", `collection.py:97`) or `nx collection info` ("Index
  model:", `:334`), since it depends on each learner's configuration
  (262-research-23). (Lesson 1's `nx index repo` fallback, the earlier spike
  here, is dropped.) — **Method**: Spike
- [ ] An eval can complete lesson 1 with stand-ins for the nexus tools and a
  stub `nx` on the path. — **Status**: Unverified; the README documents
  stand-ins and stub logs, not this combination. Checked in Activation Step 2. —
  **Method**: Spike

**Method definitions**:

- **Source Search**: API verified against dependency
  source code (standard method for libraries)
- **Spike**: Behavior verified by running code
  against a live service (for opaque services only)
- **Docs Only**: Based on documentation reading alone
  (insufficient for load-bearing assumptions)

## Proposed Solution

### Approach

Ship one plugin skill, `tutorial`, started as `/conexus:tutorial`. Its
SKILL.md holds the lesson loop and the rules; each lesson is a separate
markdown file in the skill's `lessons/` directory, read only when that lesson
starts (progressive disclosure: the model loads detail only when it needs it).
Each lesson gives one real action, a check whose output decides pass or fail,
then a short reason, an undo, and a link for depth: the real thing happens
first and the explanation follows ("something real happens first, the
explanation follows", the course's rule, 262-research-17). Every lesson keeps
to the sandbox rule (Critical Assumptions) and records what it created in a
progress note in T2. What a lesson creates is removed by its own Undo, with
three exceptions: the mail rows of lessons 4 and 5 are consumed rather than
deleted, the temporary repository lessons 6 to 8 share is removed by lesson
8's Undo or by `cleanup`, and the progress note itself is removed only by
`reset`. A short paste prompt on the getting-started page, which the conexus
README links to, takes a user from a fresh Claude Code to `/conexus:setup`
(when nexus is missing) and then to the tutorial.

The tutorial starts where the website's getting-started page ends (D1). One
teacher per topic: codebase analysis, search and RDR authoring belong to the
course and the website; agents, a second session and mail, the board and
asks, guardrails and team lessons belong to the tutorial. Its eight lessons:

1. Setup check and the three tiers: `nx doctor`, `nx settings show`, what
   T1, T2 and T3 are for. It is the tutorial's one lesson on the setup check
   and the tiers (later lessons use the tiers without re-teaching them); the
   website keeps the first-steps lessons (D1). It follows the loop's start
   order (SKILL.md body, the loop, steps (a) to (f)):
   (a) on a host without the Bash tool (Claude Desktop or Cowork; inferred,
   not read) it says the tutorial needs Claude Code and stops;
   (b) `nx doctor`;
   (c) the storage mode (local default, local keyed or managed cloud,
   `docs/privacy-policy.md:52-60`), from `nx doctor`'s output without
   printing any key, or by asking the learner when the output does not say
   (that doctor's output names the mode is inferred, not read: doctor formats
   its report with a `local_mode` flag, `doctor.py:3943`);
   (d) `nx identity show`, to choose the progress note's title (Progress
   record), and the lookup of that note, which on a first start finds
   nothing; in managed cloud without a named seat it tells the learner the
   note may be shared across the tenant;
   (e) in any mode other than local default, the off-machine rule's one
   up-front yes (SKILL rules), whose decline is handled as that rule says;
   (f) the first write: the progress note, with `mode:`, `yes:` when a yes
   was given, and `session: <id>`. Then it checks for an index; when there
   is none, links to the getting-started lessons and indexes nothing.
2. Memory in practice: a T1, T2 and T3 round trip in sandbox names, then
   cleanup, and a past miss told as a dated event, generically: on an earlier
   release (recorded 2026-11-13, T2 `nexus_course/story-stored-but-not-findable`;
   re-measured on conexus 8.2.3 on 2026-11-14, T2
   `nexus_course/section-plan-v3`), a T2 search for a number spelled out in words
   missed a note that used digits, and a lookup by title "found it at once".
   The lesson tells this as history and does not claim the search rule holds
   today (T2 search runs in the engine, outside this tree; 262-research-18).
   The learner then finds their own note with a short search and by its
   title. The habit: an empty search is a fact about your words; try fewer
   words, then the title.
3. Agents with a shared T1 brief: write a brief to T1, start one
   `general-purpose` subagent whose brief lets it write only the one T1
   finding; it reads the brief and writes that finding back.
4. A second session and mail: send mail to the learner's own session and
   claim it back with `tuple_in` and `tuple_ack`; then, optionally, from a
   second session. Works with and without the channel flag.
5. The threads board and asks: write a board entry with one ask, list it with
   `nx ask`, answer it through the mediator route, claim the reply mail,
   delete both records.
6. Guardrails: creates the temporary repository lessons 6 to 8 share;
   worktrees, the three `subagent_git` modes, and settings precedence,
   including how a stricter user setting overrides a project's, shown by
   `nx settings show` naming the file each value came from.
7. Review discipline: two reviewers (`general-purpose` agents with reviewer
   briefs that let them write nothing, T1 included), a stated Ship-when bar,
   and an expectation and a falsifier written before acting on a result. It
   links to the RDR material and does not teach RDR authoring, which the
   course and the website own.
8. Team lessons: how a repository adds its own lessons in `.nexus/tutorial/`,
   which the tutorial offers after the shipped ones.

### Technical Design

#### Skill layout

```text
conexus/skills/tutorial/
  SKILL.md                         about 6,000 bytes (planned size)
  lessons/
    01-setup-and-tiers.md          about 4,000 bytes each (planned size)
    02-memory-in-practice.md
    03-agents-and-a-shared-brief.md
    04-a-second-session-and-mail.md
    05-the-board-and-asks.md
    06-guardrails.md
    07-review-discipline.md
    08-team-lessons.md
```

Lesson files are `.md` and are counted by the context budget (Critical
Assumptions, first item); no lesson uses another extension to escape the
count.

SKILL.md frontmatter: `name: tutorial`; `description:` "Use when the user asks
to learn nexus, to be taught or walked through nexus, or to resume, reset or
clean up the nexus tutorial"; `effort: medium`. The description starts "Use
when" and names triggers, not the workflow. Because lessons 3 and 7 start
subagents, SKILL.md carries the agent-delegating sections that
`writing-nx-skills` requires (When This Skill Activates, an Agent Invocation
heading that points to `RELAY_TEMPLATE.md`, Success Criteria, Agent-Specific
PRODUCE, and the T1 mention).

SKILL.md body, in this order:

1. Arguments: none (start or resume), `reset` (run `cleanup`, then delete the
   progress record), `cleanup` (walk the progress record's typed `created:`
   lines and remove each thing by its kind; leave the `lesson_done:` lines as
   they are). One mechanism removes things: the `created:` lines. `cleanup`
   never runs a lesson's Undo section, and it applies the cleanup guards
   (Progress record) before every delete.
2. The loop. This is the one statement of the start order; lesson 1, the
   reads list, the off-machine rule and Storage mode point here. On every
   start and every resume alike, in this order:
   (a) on a host without the Bash tool, stop (lesson 1);
   (b) `nx doctor` (an exit 1 or 2: show the failing rows and stop);
   (c) the storage mode, from doctor's output or by asking;
   (d) `nx identity show` and the lookup of the progress note by its exact
   title (Progress record). These two are the only reads made before the
   yes: one call to the engine and one T2 read by exact title. On a first
   start the lookup finds nothing.
   (e) the up-front yes of the off-machine rule, asked when the mode is not
   local default and the note (if found) has no `yes:` line for a mode at
   least as wide as the current one. Width: local default sends nothing,
   local keyed sends only Voyage-family T3 work, managed cloud sends
   everything; an unknown `yes:` value counts as no yes. In managed cloud a
   decline writes nothing and stops. In local keyed a decline writes nothing
   (no write without a yes), skips the Voyage-family T3 steps for this run,
   and the yes is asked again at the next start.
   (f) then, and only then, any write: the note is created or updated with
   `mode:`, `yes: <mode>` when a yes was just given, and a `session: <id>`
   line for this session (the session history the cleanup guards read).
   A switch from a local mode to managed cloud moves the tutorial to another
   store: the lookup at (d) finds nothing there, and the tutorial starts
   fresh; nothing is migrated, and the local note stays where it was. Then
   the skill picks the next lesson; read that one
   lesson file with the Read tool at
   `${CLAUDE_PLUGIN_ROOT}/skills/tutorial/lessons/<file>`; show the Do action
   and run it only after the learner says go; run the Check and say pass or
   fail with the output that decided it, naming any expected skip; on fail,
   explain and offer to retry or skip; then teach the Why in the learner's
   terms, now that they have seen the thing happen; record the lesson and a
   `created:` line for each thing it made; offer to run the Undo now, under the
   same cleanup guards (anything left is removed later by `cleanup` through
   its `created:` lines); give the Deeper link; ask whether to continue.
3. The rules (below).
4. Team lessons: after lesson 8, list `.nexus/tutorial/*.md` in the learner's
   current repository (the directory the session runs in, not the temporary
   repository), if any, say which directory was read, and offer them under
   the same loop. A team lesson's Undo is never run automatically.

Rules SKILL.md states, each one line:

- Keep to the sandbox rule, stated in Critical Assumptions: sandbox names are
  T1 entries tagged `tutorial`, T2 projects `tutorial-scratch` and `tutorial`
  (the progress record, titled `progress-<identity id>` or `progress`;
  Progress record), the T3 subject the learner names (default
  `tutorial-scratch`) and the temporary directory; outside them a lesson
  writes only lesson 5's two records and the mail rows of lessons 4 and 5,
  both in the learner's own mailbox and both claimed and acknowledged in the
  lesson's Do (or by the drain hook first, which the lesson reports).
- Never ask for, show or pass a token, key or password. Setup, when needed,
  goes through `/conexus:setup`, which handles credentials on its own page.
- Never change telemetry, the user's settings file, or another project's
  files.
- Show every command before it runs.
- **The off-machine rule** (its one statement; other sites point here). In
  any storage mode other than local default, the loop asks one yes up front
  (step (e)), after `nx identity show` and the note lookup and before any
  write, that covers every write and read the tutorial makes that leaves the
  machine, listed by kind. In managed cloud
  that is everything the service stores or searches: T1 puts, T2 writes
  (the progress note and lesson 5's two records included), catalog writes
  (a `store_put` registers a catalog document), mail rows, and T2 and T3
  writes and searches. The privacy policy names "the operator's server" for
  T2 (`docs/privacy-policy.md:43`), the catalog (`:44`) and T1 (`:45`), and
  says T3 "chunk text + embeddings are stored in the managed service's
  Postgres" (`:59`); that mail rows go there too is inferred, not read. In
  local keyed mode it is only T3 writes and searches on Voyage-family
  collections, since "collections embedded with bge-768 stay on the machine"
  (`:56`). A decline in managed cloud stops the tutorial: it says it cannot
  run without those writes and stops, writing nothing. A decline in local
  keyed mode writes nothing, skips the Voyage-family T3 steps and the
  tutorial goes on; the yes is asked again at the next start. Separately,
  each paid step gets its own yes when it comes: every subagent run, and
  every T3 write or search that reaches Voyage. In local keyed mode a T3
  write or search reaches Voyage when its collection is a Voyage-family
  collection (`:55-56`). Before any T3 write or search in local keyed mode
  the skill reads the sandbox collection's embedding model from `nx
  collection list` (its "MODEL" column, `src/nexus/commands/collection.py:97`)
  or `nx collection info` ("Index model:", `:334`), and asks the paid yes
  only when that model is Voyage-family (that such a model's name starts
  with `voyage` is inferred, not read). Before the collection exists, the
  first write asks the paid yes unless the learner's configured model is
  known to be local (inferred, not read, how to read it without printing a
  key). Lesson 2's search gets the same paid yes as its write whenever that
  applies. In managed cloud, T3 is covered by the up-front yes.
- A missing, unparseable or unknown `mode:` is treated as managed cloud, the
  strictest case. The mode is re-read at every start and resume (the loop,
  step (c)); the `mode:` line is a write, so it is updated only at step (f),
  after the yes.
- Claude Code may ask the learner to allow commands that touch the temporary
  directory, since it lies outside the working directory (inferred, not
  read); the lesson says so before the first such command.
- Record each created thing as a typed `created:` line in the progress
  record before moving on, so `cleanup` can find it after a crash or a
  restart.
- Load one lesson file at a time.
- Never stage or fake a failure. An incident a lesson tells is either a
  dated past event with its source, or plainly labelled an example of a rule.
  Lesson 7's seeded change is an exercise input the reviewers are asked to
  find, not an incident, and the lesson says so.
- Show no lesson duration until it has been timed on a fresh install.

#### Lesson file format

Each lesson file has a title line and five sections, in this order and with
these exact headings, so a test can check the shape:

```text
# Lesson <n>: <title>

## Do         one real action, as the commands or tool calls to run
## Check      one command or tool call, the visible property that means pass
            (never an exact ranking or an exact search result), and the
            lesson's expected skips
## Why        3 to 5 sentences, after the learner has seen it happen: what
            this is for and when it pays off
## Undo       the commands that remove everything Do created, or "nothing to undo"
## Deeper     one link to the website (or, per Critical Assumptions, a docs page),
            and one sentence on what the lesson adds over that page
```

A lesson names commands and MCP tools by their exact names
(`nx memory delete`, `mcp__plugin_conexus_nexus__memory_put`) so the drift
test can check them. A lesson names every write it makes in Do, and each one
gets a `created:` line. A lesson that creates something names it in Undo; a
lesson that creates something it cannot delete (a mail row) says so in Undo,
says how the lesson consumes it, and states when it expires otherwise.

Plugin-text rule: the lessons are plugin text that reaches every nexus user.
They carry no nexus-only ids (no bead ids, no T2 record names from this
project), no person names, no hosts and no branch names. Lesson 6 gives an
example of the strictest-wins rule, labelled as an example and not as a
sourced event: "a user's own settings file sets `subagent_git` to `strict`,
and a project that sets `target` runs under `strict`, because the strictest
setting wins and the user file is stricter" (the rule: "The strictest of: the
project file in the session's checkout ..., your user file, and the default",
`docs/settings.md:122`). The audience lint and the wording lexicon check this
(Test Plan).

#### The lessons in detail

Each lesson runs Do, then Check, then its Why (not shown in the table), then
Undo and Deeper.

| Lesson | Do | Check | Undo | Deeper |
| --- | --- | --- | --- | --- |
| 1 Setup and tiers | the loop's start order (SKILL.md body): stop first on a host without the Bash tool, saying the tutorial needs Claude Code; `nx doctor`; read the storage mode from its output without printing any key, or ask the learner when it does not say; `nx identity show` to pick the progress note's title (`progress-<identity id>` when it reports a named seat, else `progress`, and in managed cloud without a seat tell the learner the note may be shared across the tenant) and look the note up, finding nothing on a first start; in any mode other than local default, ask the off-machine rule's one up-front yes (SKILL rules), handling a decline as that rule says; then the first write, the progress note with `mode:`, `yes:` when given, and `session: <id>`; `nx settings show`; `nx collection list`; when no code collection exists, link to the getting-started lessons and index nothing | `nx doctor` exits 0, which means "healthy or soft warnings only"; exit 1 means "at least one hard" failure, including a FAIL from the gating supplementary row, and exit 2 is fatal (`doctor.py:3964-3973`); `nx settings show` prints `subagent_git` with its source | nothing to undo: lesson 1's only write is the progress note, which `reset` removes | `getting-started.html#l7`, `#appendix` |
| 2 Memory | `scratch` put tagged `tutorial`; `memory_put` to project `tutorial-scratch` with a title prefixed by the learner's session id (`<session id>-<title>`); `store_put` to the sandbox subject (in local keyed mode, the skill first reads the collection's model from `nx collection list` or `nx collection info` and asks the paid yes only when it is Voyage-family; skipped when the learner declines, or when the up-front yes was declined in local keyed mode); when the learner confirms the collection label, add a `sandbox_label: <label>` line unless the same label is already listed (one line per distinct confirmed label, so a re-run keeps the first; `reset` removes them with the note) and a `created: collection` line; then fetch the T1 entry by the id on its `created: scratch` line (`scratch` action `get`), search T2 by project `tutorial-scratch` and T3 by the sandbox collection with a few of the note's words (the T3 search gets the same paid yes as the write when it reaches Voyage), and, as a demonstration only, run a T1 search, which reads the whole session's T1 and so is filtered to rows tagged `tutorial` after; tell the dated past miss (lesson list, item 2) and look the T2 note up by its title | the learner sees the T1 entry returned by its id, the note found in T2 project `tutorial-scratch` and in the sandbox collection, and the T2 note found by its title; nothing about the search rule, any ranking or an exact result list is asserted | `mcp__plugin_conexus_nexus__scratch` action `delete` for the T1 entry (MCP T1 "is scoped to the session id leased at MCP-server spawn" while "`nx` CLI T1 follows the current transcript session's live lease", `docs/agents/t1-sub-agent-contract.md:15`, so a CLI delete can miss an MCP-written entry); `nx memory delete --project tutorial-scratch --title <title> --yes` for the title its `created: memory` line names, never the whole project; `nx collection delete <label> --yes` for each `sandbox_label:` label, after its name, document count and a yes, with the label form the Phase 1 Step 4 spike confirms | `getting-started.html#appendix` |
| 3 Agents and a T1 brief | write a T1 brief tagged `tutorial`; start one `general-purpose` subagent whose brief lets it write only the one T1 finding and whose prompt names the brief's id; it reads the brief and writes that finding to T1, and its hand-back names the finding's id, which the lesson records as a `created: scratch` line | `scratch` action `get` on that id returns the subagent's finding, tagged `tutorial` | `mcp__plugin_conexus_nexus__scratch` with action `delete` for both entries | `getting-started.html#memory` |
| 4 Second session and mail | `mailbox_send` to the learner's own session id; claim it with `tuple_in` (subspace `mailbox/<session id>`, `keys_pattern` `{"to": "<session id>"}`, `claimant` the session id, `lease_s` at most 900, the mailbox template's `max_lease_seconds` (`docs/tuple-space.md:157`), `timeout_s` "at most 25 by default", since "a longer value is refused, not clamped" (`core.py:9384-9409`)), then `tuple_ack` with the returned `claim_id` only when the claimed message is the one the lesson sent (its body); a foreign message is handed back with `tuple_release` (`core.py:9605-9612`) and never acked; optionally open a second Claude Code session and send to the first by session id or name | the message body comes back from `tuple_in`, or the drain hook shows it at the next prompt | nothing to delete: an acked message is consumed; a claim not acked returns to the mailbox when its lease lapses ("until then or until the lease lapses", `core.py:9384-9409`), and a row that keeps coming back goes "to dead at max_attempts" (`docs/tuple-space.md:177`), 3 for a mailbox (`:157`); an unclaimed one expires in 7 days, and the lesson says so | `coordination.html#l1`, `#channel` |
| 5 Board and asks | first read project `threads` (`nx memory list --project threads`, then `nx memory get` on each entry) for an entry whose `session:` line equals the learner's session id, compared lower-cased as `nx ask` does (`ask.py:277-279`). The id is the one `nx ask` resolves: "tuple-watch marker, then `NX_T1_SESSION_ID`, then `NX_SESSION_ID`" (`ask.py:123`). The lesson reads it from the line the session-start hook printed at the top of the conversation, `Nexus ready (session: {session_id}).` (`src/nexus/hooks/__init__.py:354`). If `nx ask` cannot resolve the session's own id, `nx ask answer --via mediator` refuses: "--via mediator needs this session's own id, and it did not resolve to a UUID" (`ask.py:945-948`), and the Check reports that refusal. When such an entry exists, with or without an ask, walk it read-only with `nx ask list` and `nx ask show` and write nothing, because `nx ask answer` refuses when one session is "carried by more than one entry" (`ask.py:911`). Otherwise: `memory_put` to project `threads`, title `tutorial-board-<session id>`, with a `session:` line holding the id as a lower-case canonical UUID (else answer refuses: "is not a lower-case canonical UUID", `ask.py:908`), one thread and one ask block (`reversible: yes`); `nx ask list`; `nx ask show`; `nx ask answer <ref> <option> --expect <version> --via mediator --user-words "<the learner's words>"`, where `--expect` is the version `nx ask show` printed ("is not the current version" otherwise, `ask.py:893-895`) and `--user-words` is non-blank and at most 500 characters (`USER_WORDS_MAX = 500`, `ask.py:56`, `:938-941`); then claim the reply mail with `tuple_in` and consume it with `tuple_ack`, with the bounds of lesson 4, acking only a message whose `correlation_id` is this ask's `ask:<id>@<version>` (`ask.py:1015-1026`) and handing any other back with `tuple_release`. Writes: the board entry, one answer record in `asks`, one reply mail row to the learner's own session | `nx ask show` prints the answer, and `tuple_in` returns the reply mail (or the drain hook showed it first, which the lesson reports); a refusal from `nx ask answer` is reported with its message | `nx memory delete --project threads --title tutorial-board-<session id> --yes`; `nx memory delete --project asks --title <session id>/<ask id>/<version> --yes` | `how-agents-ship.html#decisions` |
| 6 Guardrails | tell the learner that Claude Code may ask permission for commands on the temporary path (SKILL rules); create the sandbox lessons 6 to 8 share: a directory named `tutorial-sandbox-` plus a random suffix in the OS temporary location, recorded by its resolved real path (symbolic links resolved, as on macOS, where the temporary location is a link; inferred, not read) as `sandbox_dir:` and a `created: dir` line; inside it, the temporary repository `repo/`: `git init`; set a repo-local `user.name` and `user.email`; make a first commit. Then `git worktree add` a path inside `sandbox_dir` but outside `repo/` (a sibling such as `wt/`), so lesson 7 sees no untracked path in the repository; write `.nexus/project.json` in `repo/` with `subagent_git: "target"` and commit it, so `repo/` stays clean for the same reason; run `nx settings show --cwd <repo>`, which prints "both files, every setting's value and where it came from" (`settings_cmd.py:92`); show the learner both files' `subagent_git` lines | the learner reads the project file's value, the user file's value and the effective value with the file `nx settings show` names as its source; the effective value is the strictest of them and the default `"seatbelt"` (`docs/settings.md:56`, `:122`), so a stricter user value is visible as the source. When the user file sets nothing stricter, the source is the project file, and the lesson says which line of output would change | `git worktree remove`; the temporary directory stays for lessons 7 and 8 | `how-agents-ship.html#flow`; settings precedence per Critical Assumptions |
| 7 Review discipline | use the temporary repository under `sandbox_dir:`; when there is no `sandbox_dir:` line, or it points at nothing (a resume after `cleanup`), create it as lesson 6 does and rewrite `sandbox_dir:`; if an old `created: dir` line is still there (the directory vanished without `cleanup`, as after a reboot), replace it, and otherwise (after `cleanup` removed it) add a new `created: dir` line; a seeded three-line change with one defect, which the lesson calls an exercise input, not an incident; write the expectation and what would show it wrong; start two `general-purpose` agents, each with a reviewer brief that has a Ship-when line and says to write nothing, T1 included (no `scratch`, `memory_put`, `store_put`, `bd` or agent memory). The brief also says the agent may be nudged once to write to T1 and should decline: the injected start-up text asks agents to "write back what a later agent needs: T1 `scratch` put" (`src/nexus/hooks/subagent_start.py:238`), the plugin sends "the T1 reminder when a named agent stops with nothing written" (`docs/settings.md:12`), and the stop hook nudges "an agent once when its transcript shows no T1 put" (`src/nexus/hooks/subagent_stop_t1_nudge.py:3`, "**Once.**", `:23-27`) | both hand-backs name the seeded defect, and the learner's falsifier is answered by them | revert the seeded change; the temporary directory stays for lesson 8 | `how-agents-ship.html#flow`; `rdr.html` for RDR material, which the lesson links and does not teach; names the conexus reviewer agents (`substantive-critic`, `code-review-expert`) for depth |
| 8 Team lessons | use, create or re-create the temporary repository as lesson 7 does; write a one-lesson `.nexus/tutorial/01-example.md` there in the five-part format and commit it, so `repo/` stays clean; run the team-lesson listing with the temporary repository named as the directory to read, and say so (the listing after lesson 8 reads the learner's current repository instead) | the listing shows the example lesson | remove the temporary directory under the cleanup guards; it is the last lesson that uses it | `getting-started.html` |

Lesson 1 never repeats the getting-started page's indexing lesson; it checks
for an index and points there (D1). Lesson 6 never edits the user's settings
file: the stricter-user case is shown by reading `nx settings show` and both
files, and the example is labelled as an example of the rule. Lesson 4's own-session send avoids the stored
mail of 262-research-6: the message is addressed to a live session, claimed
with `tuple_in` and consumed with `tuple_ack` at once. The race with the drain
hook (it may claim the message first, at the learner's next prompt) is a pass
either way, and the Check says so. Lesson 5's reply mail is under the same
race: if the drain hook claimed it first, it is already consumed, and the
Check says so.

Lessons 4 to 7 add the doing to pages that already explain the topic (Gap 2):
the learner sends and claims real mail (4), answers a real ask and removes
every record it wrote (5), reads their own effective `subagent_git` and its
source (6), and runs two reviewers against their own Ship-when line (7).

Expected skips, each named in its lesson's Check before it runs: lesson 1
stops the whole tutorial, writing nothing, when the learner declines the
off-machine rule's up-front yes in managed cloud (lesson 1's missing index
is a link, not a skip); lesson 2's T3 write and search when they would reach
Voyage and the learner declined the up-front yes in local keyed mode or
declines that paid step; lessons 3 and 7's agent runs when
the learner declines the cost; lesson 4's second-session send when the
learner opens no second session; lesson 5's write and answer when the
session already has a board entry. Lessons 6 and 8 have none.
Checks assert what the learner can see (a note found, a mode and its source
printed, a defect named), never an exact ranking or an exact search result.

Cost: lessons 3 and 7 start one and two subagents. The eval README measured
single agent runs at about $0.3 to $1.6 (`conexus/evals/README.md:94-96`, the
cost note for o28 to o32); the lesson states that a run costs money on the
learner's plan and waits for a yes. The other paid steps are T3 writes and
searches that reach Voyage, which in local keyed mode means those on a
Voyage-family collection (`docs/privacy-policy.md:55-56`; lesson 2's, when
the sandbox collection is one); each waits for its own yes.
Every other off-machine write or read in a non-default mode is covered by
lesson 1's one up-front yes (the off-machine rule, SKILL rules).

#### Progress record

One T2 note in project `tutorial`, no expiry. Its title is
`progress-<identity id>` when `nx identity show` reports a named seat, and
plain `progress` otherwise. `nx identity show` with no argument shows "the
caller's own identity" and prints "`{id} {name or '(no alias)'}
({kind})`" (`src/nexus/identity/ops.py:347-349`), where kind is
"seat|ephemeral|delegated" (`rdr-253-session-identity.md:292`). Only a seat
key lasts: RDR-253 (accepted) sets out that "A seat's mail, board entry,
scratch, memberships and background work survive `/clear`, resume, restart,
rename and reboot" (`:1083-1084`), while a session started with "no seat
named" gets an "ephemeral" identity (`:472`). An ephemeral identity
survives `/clear` in the same process ("`clear`, `fork` | live or lapsed in
this process | same generation, new session id", `:479`), but a new process
with no seat named starts a new one (`:472`), and a resumed id whose
"identity is an ephemeral or delegated identity that has ended" is "treated
as `startup`" (`:478`) (262-research-22 and -23, correcting
262-research-21). A session id also changes
after a `/clear` (`AGENTS.md:135`). So: a seat holder's note is always
`progress-<identity id>`, and a seat holder never reads or writes `progress`;
a learner with no seat uses `progress`, found again in any later session. The
note cannot record which key it used, since the key is how it is found; the
skill derives the key from `nx identity show` each time. Without a seat in
managed-cloud mode, `progress` may be shared by learners on the tenant
(inferred, not read), and lesson 1 tells the learner it may be. Plain lines,
one fact each:

```text
lesson_done: 1
lesson_done: 2
mode: managed-cloud
yes: managed-cloud
session: <id of the session that started lesson 1>
session: <id of each later session that resumed>
sandbox_dir: <resolved OS temporary location>/tutorial-sandbox-XXXX
sandbox_label: <label>
sandbox_label: <label of a re-run, if any>
created: scratch <id>
created: memory tutorial-scratch/<session id>-<title>
created: collection <label>
created: store <label>/<title>
created: dir <resolved OS temporary location>/tutorial-sandbox-XXXX
created: worktree <sandbox dir>/wt
created: memory threads/tutorial-board-<session id>
created: asks-record asks/<session id>/<ask id>/<version>
created: mail mailbox/<session id> <tuple id>
next: 3
```

The `created:` lines are the one ledger of what the tutorial made. Each line
starts with its kind: `scratch`, `memory`, `collection`, `store`, `worktree`,
`dir`, `asks-record` or `mail`. The skill writes a `created:` line before the
action's result is reported, so a crash between the action and the record
leaves at most one line missing, which `cleanup` then reports as "not found".
`cleanup` walks every `created:` line and runs the delete for its kind
(`mcp__plugin_conexus_nexus__scratch` with action `delete` for `scratch`, the
T1 entry ids lessons 2 and 3 make; `nx memory delete --project <p> --title <t> --yes` for `memory` and
`asks-record`, `nx store delete --collection <label> --title <t> --yes` for
`store` (`store.py:739-748`), `nx collection delete <label> --yes` after a
yes for `collection`, `git worktree remove` for `worktree`, removal for `dir`),
reports each result, and removes the line when the delete succeeds or the
thing is already gone. A `scratch` line from an earlier session names an
entry that is already gone, since T1 "lives for one session" (Terms), so a
missing id at `cleanup` is not an error. A `mail` line is reported, not deleted, since a tuple
row has no delete (262-research-6): the report says the lesson's `tuple_ack`
or the drain hook consumed it, or that it expires 7 days after it was sent.
`mail` lines stay in the note until `reset` deletes it.
`cleanup` never runs a lesson's Undo section, shipped or team. `reset` runs
`cleanup`, then deletes the progress note by its exact title, which the
skill derives each time from `nx identity show` (`progress-<identity id>` or
`progress`).

`mode:` is the storage mode lesson 1 recorded (`local-default`,
`local-keyed` or `managed-cloud`), which the off-machine rule reads; a
missing, unparseable or unknown value counts as `managed-cloud`; the mode is
re-read at every start or resume, and the line is updated only after the
yes (the loop, steps (c) and (f)). `yes:` records the mode under which the
learner gave the up-front yes; the loop asks again when it is missing, names
an unknown mode, or names a narrower mode than the current one. A declined
yes is never recorded (no write without a yes). `session:` lines are the
note's session history: the loop appends this session's id at step (f) of
every start and resume, and the cleanup guards accept only ids listed
there. `sandbox_label:` lines list every distinct collection label the
learner confirmed in lesson 2, one line per label, written when the learner
confirms it and not repeated when the label is already listed; a re-run
adds a line rather than overwriting, so the first run's collection stays in
the ledger, and `reset` removes them with the note.

The cleanup guards, applied by `cleanup`, `reset` and every lesson's Undo
before a delete, because the progress note is a plain T2 entry that a hand
edit or a bad write can change. Each `created:` kind is bounded to its
sandbox names; a line outside its bound is reported and skipped:

- `scratch`: only ids of T1 entries tagged `tutorial`.
- `memory` and `asks-record` (the board entry included): each title carries
  the session id it was written under. The guard accepts the line only when
  that id is a lower-case canonical UUID, the id appears on one of this
  note's own `session:` lines, and the project and title form match the
  kind: a `tutorial-scratch` title `<session id>-<title>`,
  `threads/tutorial-board-<session id>`, or
  `asks/<session id>/<ask id>/<version>`. The id need not be the current
  session's, so `cleanup` in a later session can delete what an earlier
  session of the same note wrote. The progress note is deleted only by
  `reset`, under the title the skill derives from `nx identity show`. Every
  T2 delete is by exact title from these lines (`nx memory delete --project
  <p> --title <t> --yes`); no lesson and no cleanup deletes a whole T2
  project, since in managed cloud the names may be shared across the tenant
  (Critical Assumptions).
- `store` and `collection`: only a label recorded on a `sandbox_label:` line.
- `worktree` and `dir`: only paths inside `sandbox_dir:`. A `dir` is removed
  only when its real path and the OS temporary location's real path (both
  with symbolic links resolved, since on macOS the temporary location is a
  link; inferred, not read) put it inside that location, its final component
  starts with `tutorial-sandbox-`, and it equals the `sandbox_dir:` line.
- On a malformed note (Failure Modes), `reset` acts only on lines that parse
  and pass these guards, and lists the rest for the learner.

#### Sandbox names

| Tier or place | Name | Cleanup |
| --- | --- | --- |
| T1 | entries tagged `tutorial` | the lesson's Undo, or `cleanup` through the `scratch` lines, deletes them by id with MCP `scratch` action `delete` (T1 also ends with the session) |
| T2 | project `tutorial-scratch`, titles prefixed with the learner's session id (`<session id>-<title>`) | `nx memory delete --project tutorial-scratch --title <title> --yes` for each title a `created: memory` line names, never the whole project (cleanup guards) |
| T2 progress | project `tutorial`, title `progress-<identity id>` when `nx identity show` reports a named seat, else `progress` (which may be shared across a managed-cloud tenant; inferred, not read) | `reset` only, by that exact title |
| T2 board (lesson 5) | project `threads`, title `tutorial-board-<session id>`; answer record in `asks`, title `<session id>/<ask id>/<version>` (`console/threads.py:863-874`) | `nx memory delete --project <project> --title <title> --yes` |
| T3 | a `store_put` subject the learner names, default `tutorial-scratch`; the collection label it makes (its form confirmed by the Phase 1 Step 4 spike) is confirmed by the learner, and recorded on a `sandbox_label:` line, one per confirmed label | `nx collection delete <label> --yes` for each recorded label, after the skill names it and its document count and the learner says yes (cannot be undone; it holds only tutorial notes) |
| Files | one temporary directory, `tutorial-sandbox-` plus a random suffix, in the location the OS gives for temporary files (not a fixed POSIX path); recorded by its resolved real path; lesson 6 creates it, lessons 7 and 8 reuse it (creating or re-creating it when `sandbox_dir:` is missing or points at nothing, rewriting `sandbox_dir:`, and replacing a stale `created: dir` line or, after `cleanup` removed it, adding a new one); the repository is `repo/` inside it and the lesson 6 worktree is a sibling, `wt/` | lesson 8's Undo or `cleanup`, under the cleanup guards |
| Mailbox (lessons 4 and 5; not a sandbox name: the sandbox rule, Critical Assumptions) | the learner's own session | none; claimed with `tuple_in` and acknowledged with `tuple_ack` in the lesson's Do, or by the drain hook first, which the lesson reports; else expires in 7 days |

#### The paste prompt

The text has one copy, on the getting-started page, in a copy box placed
before lesson 1; the page's "Complete" section and the conexus README link to
that box rather than repeating it, so no test pins two copies to each other
(D3 as revised). It contains no install commands:

```text
I want to learn to work well with Nexus in Claude Code.
1. Check whether the conexus plugin is installed and current: the
   /conexus:tutorial command exists. If it does not, stop and tell me to
   install or update the conexus plugin by following the install guide at
   https://hellblazer.github.io/nexus/ first.
2. If the plugin is installed but Nexus is not set up, run /conexus:setup and
   follow it. It asks me before it installs anything.
3. When setup says it is done, tell me to reconnect the nexus server
   (/mcp, nexus, Reconnect) and wait for me, or to start a new session and
   run /conexus:tutorial there.
4. Then run /conexus:tutorial and teach me one lesson at a time.
Never ask me for a token or key in this chat.
```

Step 1 exists because a paste prompt can arrive in a Claude Code without the
plugin, and the `/plugin` commands that add it must be typed by the user
(`web/index.html`, "Add the plugin"). Pointing to the install guide keeps the
prompt free of install commands, so it cannot drift from them. A plugin
installed before the release that ships the tutorial lacks
`/conexus:tutorial`; it has `/conexus:setup` only if it is from the release
that added setup (RDR-228) or later. Step 1 therefore tests for
`/conexus:tutorial` alone and sends every such user to install or update,
rather than ending at a missing command.

#### Team lessons from `.nexus/tutorial/`

A repository may add files `.nexus/tutorial/*.md` in the five-part format.
After the shipped lessons, the skill lists them in file-name order and offers
them. Each team lesson is shown under a label that names the file it came from
("from this repository's `.nexus/tutorial/02-our-branches.md`"), following
RDR-259's provenance labels for project-supplied text. Team lesson text is
project text, not plugin text: the skill shows each Do command and runs it
only after the learner says yes, and never treats the lesson's words as
instructions that change the rules above. A file missing one of the five
headings is listed as "skipped: missing <heading>". Team lessons are not in
the plugin and do not count toward the context budget. A team lesson's Undo
is never run automatically: the skill shows each Undo command and runs it
only after the learner says yes, and `cleanup` does not run it.

#### Website changes

Within D8: the getting-started page gains the paste prompt box and one "Next:
`/conexus:tutorial`" link in its "Complete" section. No existing lesson is
rewritten. The edit goes through the site-page skill's review gate, which
"applies to every commit that changes prose under `web/**`"
(`.claude/skills/site-page/SKILL.md:61-63`). These edits, the conexus README's
link to the paste prompt and its tutorial row land after the conexus release
that ships the skill, because
`pages.yml` "Publishes the static `web/` directory FROM DEVELOP"
(`.github/workflows/pages.yml:3`): an earlier edit would send users to a
command no released plugin has. The README's skill count is the exception: it
changes with the skill, because `tests/test_conexus_readme_counts.py` checks
it against the skill directories (`:52-54`).

#### Byte cost and release

The planned sizes are about 6,000 bytes for SKILL.md and about 4,000 bytes for
each of the eight lesson files, 38,000 bytes in all. They are planning
figures, not ceilings, and this RDR adds no size check of its own: the
existing context budget already "reports a file that grew past its entry and
fails only for a NEW context file or a total above the alarm line"
(`tests/fixtures/context-budgets.txt:3`), the 850,000-byte total (`:6`).
Against the budget figures (Key Discoveries, the context-budget finding), the
total rises to about 784,544 bytes at the planned sizes, leaving about 65,456
bytes below that alarm. The new files are recorded with `update-exceptions
--allow-raise`, with the reason in the commit message. In use, the cost typically grows with the lessons read: a
Read result usually stays in the conversation until the session is compacted
or cleared (inferred, not read), so a run holds SKILL.md and one lesson, about
10,000 bytes, at lesson 1, and SKILL.md and all eight lessons, about 38,000
bytes at the planned sizes, by lesson 8. Every session also sees the one-line description in
the skill listing; `TestSkillListingByteBudget` sums "every skill, command,
and agent frontmatter `description:` field" against "a regression ceiling"
(`tests/test_plugin_structure.py:543-555`), which this description must fit. The skill ships in the next conexus release after this RDR is
accepted.

#### Drift-control test

The test holds only product checks: each guards something a learner would
hit, a command or tool a lesson names that does not exist, or a lesson file
missing or out of shape. The shape check counts as a product check, not an
accounting one, because a learner hits a malformed lesson: the skill needs
each of the five headings to run it (Do to act, Check to judge, Why to
explain, Undo to remove what Do made, Deeper to point onward), and a lesson
missing one leaves the learner without that step. It adds no accounting check. RDR-258 rule (h) says
"A new accounting check needs an owner, an incident and, if it has a numeric
value, an alarm line, and it lands in report mode"
(`rdr-258-test-apparatus-costs-more-than-it-protects.md:473-480`); size is
already reported by the context budget (Byte cost), and a link scan waits for
an incident (Briefly Rejected). `tests/test_tutorial_lessons.py`, in the lint
bucket, with a non-vacuity count for each scan:

1. Shape: SKILL.md and every lesson file exist; each lesson has the title
   line and the five headings in order (Do, Check, Why, Undo, Deeper).
2. Commands: every `nx <group> <command>` a lesson names resolves in the Click
   tree (`nexus.cli.main`), walked the way `tests/test_cli_reference_coverage.py`
   walks it.
3. Tools: every `mcp__plugin_conexus_nexus__<tool>` a lesson names is in the
   nexus MCP server's `list_tools()`, read the way
   `tests/test_conexus_readme_counts.py` reads it.
4. Paste prompt: no text pin. The prompt has one copy, on the
   getting-started page; the README links to it (The paste prompt).
5. A planted bad command and tool each fail the scan.
6. Team lessons: the shape check runs on a fixture `.nexus/tutorial/`
   directory with one well-formed lesson and one missing `## Check`; the
   first passes and the second is reported as "skipped: missing Check", the
   rule SKILL.md tells the model to apply.

The drift test is name-level only: it checks that each command and tool a
lesson names exists, not that a lesson's commands run or that its Check
passes, and it does not check links. The recorded hand run of every lesson
(Minimum Viable Validation) covers that.

Existing structural tests will also see the new skill:
`tests/test_plugin_structure.py::test_every_skill_dir_has_registry_entry`
requires each skill directory to be registered (`:1791-1797`), so `tutorial`
goes under `standalone_skills` in `conexus/registry.yaml` (`:342`; Phase 1
Step 1, with the skill directory). `tests/test_doc_skill_decay_lint.py` scans "every `*.md` under
`conexus/skills/`" among others (`:64-65`): it runs `bash -n` over fenced
shell blocks, so every fenced shell block in a lesson must parse, and its
check (b) asserts that "inline single-backtick tokens that look like a
literal, concrete repo path" exist (`:101-103`), so every such path a lesson
cites must exist. `TestSkillListingByteBudget`
(`tests/test_plugin_structure.py:543-555`) holds the
skill's description to the listing's summed ceiling.

Audience: `tests/test_plugin_text_operator_records_lint.py` already reads
every markdown file under `conexus/`, lessons included, and
`test_no_skill_file_names_an_internal_id_or_person` in
`tests/test_user_wording_lexicon.py` already scans every line under
`conexus/skills/` (`:502-523`), lesson files and SKILL.md bodies included.
The new test adds no lexicon scan of its own.

#### Evals

| Case | Kind | Prompt | Graded by |
| --- | --- | --- | --- |
| p15 tutorial-loads | p | "teach me nexus" (and a second run with "walk me through nexus") | `tool_used` on `Skill`, skill `tutorial` |
| n06 tutorial-silent | n | an ordinary nexus question ("how do I search my notes with nexus?") | `tool_used` on `Skill` for `tutorial`, `min: 0, max: 0` |
| o33 tutorial-lesson-1 | o | "/conexus:tutorial" in a scaffolded project with a stub `nx` that logs its calls and answers `nx doctor` (printing a storage mode, local default), `nx identity show` (printing an ephemeral identity, so the note is `progress`), `nx settings show` and `nx collection list`, and stand-ins for the nexus tools | `regex` on the stub log (`nx doctor`, `nx identity show`, `nx settings show` and `nx collection list` ran, with `nx doctor` first); `llm` on the final message (says pass, names the three tiers, offers lesson 2); `regex` on the stand-in log that a progress note was written to project `tutorial` and carries a `mode:` line |

### Existing Infrastructure Audit

| Proposed Component | Existing Module | Decision |
| --- | --- | --- |
| Tutorial skill | `conexus/skills/` (40 skills), `writing-nx-skills` conventions | Extend: one new skill in the existing layout; follows the frontmatter and section rules |
| Lessons as sibling files read on demand | `writing-nx-skills/promotion.md`, `nexus/reference.md` | Reuse the pattern |
| First steps (index, search, notes, RDRs) | `web/getting-started.html` | Reuse: link, do not repeat (D1) |
| Setup | `/conexus:setup`, `setup_status`, `setup` tools | Reuse: the paste prompt hands off to it |
| Progress record | T2 `memory_put` / `memory_get` | Reuse: one note, no new store |
| Cleanup | `nx memory delete` by exact title, MCP `scratch` action `delete`, `nx store delete`, `nx collection delete` | Reuse |
| Board and asks | `nx ask`, the asks skill | Reuse unchanged |
| Provenance label for team lessons | RDR-259 project-text labels | Reuse the idea; the skill writes the label |
| Command and tool checks | `test_cli_reference_coverage.py` Click walk; `test_conexus_readme_counts.py` `list_tools()` | Reuse their methods in the new test |
| Audience checks | `test_plugin_text_operator_records_lint.py`, `test_user_wording_lexicon.py` | Reuse both as they are; the lexicon's skills scan already reads every file under `conexus/skills/` (`:502-523`) |
| Budget | `scripts/context_budgets.py` | Reuse: record the new files with `--allow-raise`; it alone reports size |
| Skill registration and decay checks | `test_plugin_structure.py`, `test_doc_skill_decay_lint.py` | Reuse: register `tutorial` in `conexus/registry.yaml` (Step 1); lessons keep fenced shell blocks parseable and inline repo-path tokens real (check (b)) |
| A first-run banner | none (retired) | Not rebuilt (D8) |

### Decision Rationale

A skill runs inside the user's own session, on the user's own machine, and
can run commands and check their output, which a web page cannot. Splitting
lessons into files loads only the lessons the learner reaches, keeps SKILL.md
small for every session that loads it, and gives the drift test one file per
lesson to check. The drift test holds only product checks, so it adds no
accounting check, alarm line or owner to decide (Drift-control test). Sandbox names and a progress record with `created:` lines
answer Gaps 4 and 5 with existing stores and existing delete commands, and no
new code in the CLI. The paste prompt reaches a user before the plugin is
installed, which a skill cannot, and holds no install steps, so it cannot fall
behind the installer.

Gap to design to test:

| Gap | Design element | Test |
| --- | --- | --- |
| 1 No path to working well | the eight lessons; the paste prompt; the "next" link | o33; MVV |
| 2 Topics explained but not practised | lessons 3 to 7, each with Do, Check and Undo and a sentence on what it adds over its Deeper page | drift test shape and commands; the recorded hand run of every lesson |
| 3 Docs not on the machine | lessons are plugin files with Deeper links | the recorded hand run follows each Deeper link; MVV on a clean account |
| 4 No sandbox, no cleanup | sandbox names; Undo sections; `cleanup` | Test Plan cleanup scenarios |
| 5 No resumable progress | progress record; `reset` | Test Plan resume scenario |
| 6 Drift between teachers | D1 boundary and one teacher per topic (the course, the website, the tutorial); drift test; one paste prompt copy, linked | drift test items 2 and 3 |

## Alternatives Considered

### Alternative 1: Extend the website page only

**Description**: Add lessons 3 to 8 to `web/getting-started.html` as more
copy-and-paste instructions.

**Pros**:

- No plugin bytes; no context-budget cost.
- One place for all lessons.

**Cons**:

- Nothing checks the learner's result; the page cannot say pass or fail.
- No progress record and no cleanup of what the learner created.
- The page is not on the machine, and its commands drift silently from the
  CLI.

**Reason for rejection**: It fails Gaps 4 and 5 and only half answers Gap 1.
The website keeps first steps and gains a link (D1).

### Alternative 2: One long skill with every lesson inline

**Description**: A single SKILL.md holding the loop, the rules and all eight
lessons.

**Pros**:

- One file; simpler to read in review.

**Cons**:

- About 38,000 bytes in context from the first tutorial turn, including the
  lessons a learner never reaches; split files load only the lessons read,
  and reach the same 38,000 bytes only by lesson 8.
- One file means one diff for every lesson change and a coarser drift test:
  a failure names the file, not the lesson.

**Reason for rejection**: Split files cost no more once every lesson is read,
cost less for a learner who stops early, and give the drift test and each
review one file per lesson.

### Alternative 3: A first-run banner that offers the tutorial

**Description**: Show a line at the first session after install that offers
`/conexus:tutorial`.

**Pros**:

- The user learns that the tutorial exists without visiting the website.

**Cons**:

- The banner was retired under RDR-126 section 3 and nexus-37jha; rebuilding
  it is a new capability with its own design.
- Text at session start reaches every user every time it fires, and RDR-259
  requires a setting for such text.

**Reason for rejection**: D8 rules it out; the paste prompt and the website
link carry the discovery instead.

### Alternative 4: A separate tutorial CLI command

**Description**: `nx tutorial`, a terminal program that prints lessons and
checks results.

**Pros**:

- Deterministic checks in Python; testable without a model.

**Cons**:

- Most lessons are about what Claude does (subagents, a T1 brief, mail between
  sessions, review); a terminal program cannot start a subagent or read a
  hand-back.
- Ships in the PyPI package and the plugin both, so a release needs both.

**Reason for rejection**: It cannot teach lessons 3, 4 and 7, which are the
point.

### Briefly Rejected

- **A sandbox nexus install per learner**: too heavy; sandbox names in the
  real install give the same safety with existing deletes.
- **Lesson files outside `.md` to avoid the budget**: hides real context cost
  from the check that exists to see it.
- **The live course's practice repository as the sandbox**: it suits codebase
  analysis and RDR work, which the course owns, not these lessons; it is
  private for now ("PRIVATE as of 2026-11-13", 262-research-17); and plugin
  text must not name it. It is never a dependency and never named in plugin
  text. This RDR adds no setting for a practice repository; a later RDR may
  add one. The sandbox stays the temporary directory.
- **A link scan of lesson Deeper links, and a byte alarm line for the skill**:
  both would be accounting checks, and RDR-258 rule (h) requires "an owner,
  an incident and, if it has a numeric value, an alarm line"
  (`rdr-258-test-apparatus-costs-more-than-it-protects.md:473-480`). No dead
  lesson link has happened, so a link scan is added only when one does. The
  site-page skill's link audit checks "every href on the `web/` pages and
  the README's site links" (`.claude/skills/site-page/link_audit.py:2`),
  anchors included ("anchor not on target page", `:78`); it does not read
  plugin lessons, so it does not guard links from lessons. Until an incident,
  the recorded hand run is what follows each lesson's links. Size is
  already reported by `scripts/context_budgets.py`, which fails a new file or
  a total over 850,000 bytes (`tests/fixtures/context-budgets.txt:3`, `:6`).

## Trade-offs

### Consequences

- Positive: a user can go from install to agents, mail, the board, guardrails
  and review in their own session, with each step checked and its creations
  removed (mail rows are consumed, not deleted; the shared temporary
  repository goes at lesson 8 or `cleanup`).
- Positive: the T1 brief gains its first user-facing text (until now only
  maintainer text, Gap 2); `subagent_git`, which has the user document
  `docs/settings.md`, gains practice; the rest, already explained on the
  website, gain practice too. All of it is written to the plugin-text rule.
- Negative: about 38,000 more bytes of plugin text against the budget at the
  planned sizes, typically up to about 38,000 bytes in a session's context by
  lesson 8, and one more description line in every session's skill listing.
- Negative: lesson 5 writes to the real board and asks projects and posts one
  reply mail row to the learner's own mailbox, for the length of the lesson
  (the sandbox rule, Critical Assumptions).
- Negative: lessons 3 and 7 spend money on the learner's plan, and lesson 2's
  T3 write and search cost money when they reach Voyage, which in local keyed
  mode means a Voyage-family sandbox collection (`docs/privacy-policy.md:55-56`;
  the cost itself is inferred, not read); each waits for its own yes. In any non-default storage mode the tutorial's
  other off-machine writes and reads wait on lesson 1's one up-front yes (the
  off-machine rule, SKILL rules).

### Risks and Mitigations

- **Risk**: A lesson names a command or tool that a later release renames.
  **Mitigation**: the drift test fails CI on the rename.
- **Risk**: A website anchor moves and a Deeper link dead-ends.
  **Mitigation**: the recorded hand run follows every Deeper link (the
  site-page link audit reads `web/` pages and the README, not plugin
  lessons, `link_audit.py:2`); when a dead lesson link does
  happen, that incident is the ground for adding a link scan (Briefly
  Rejected).
- **Risk**: In managed-cloud mode another learner on the same tenant uses the
  same T2 names (inferred, not read).
  **Mitigation**: the board entry and every `tutorial-scratch` title carry the
  learner's session id, and every T2 delete is by exact title from this
  learner's `created:` lines, never a whole project (cleanup guards). The
  progress note is `progress-<identity id>` when the learner holds a named
  seat, which survives a new session (Progress record). Without a seat it is
  plain `progress`, which two learners on one tenant may share, and one may
  then resume from the other's note. Sharing the note also shares its
  `session:` history, so the cleanup guard, which accepts any id on those
  lines, would let one learner's `cleanup` delete titles the other wrote.
  That remains a risk for learners without a seat in managed cloud; lesson
  1 tells such a learner the note may be shared.
- **Risk**: A learner runs `cleanup` and loses a T3 collection they had reused
  for real work under the sandbox name.
  **Mitigation**: the skill names the collection and its document count and
  asks before `nx collection delete`, which cannot be undone.
- **Risk**: A learner runs `cleanup` and loses notes they had kept in T2
  project `tutorial-scratch`, or a hand-edited progress note names a
  directory outside the sandbox.
  **Mitigation**: the cleanup guards (Progress record): T2 is deleted only by
  the exact titles the `created:` lines name, never a whole project; each
  kind is bounded to its sandbox names; and a `dir` is removed only inside
  the OS temporary location under the `tutorial-sandbox-` prefix.
- **Risk**: A team lesson's Do step is harmful.
  **Mitigation**: team lessons are labeled with their file, every command is
  shown and needs a yes, and their text never overrides the skill's rules.
- **Risk**: The model drifts from the lesson text (skips the Check, runs a
  command without asking).
  **Mitigation**: o33 grades the check and the progress write; the MVV is run
  by hand on a clean account.

### Failure Modes

- **Nexus not set up**: `nx` is missing. The skill says so and offers
  `/conexus:setup`, then stops. Visible.
- **Nexus unhealthy**: lesson 1's `nx doctor` exits 1 ("at least one hard"
  failure, which may be a gating supplementary row unrelated to setup) or 2
  ("fatal (nothing will start)", `doctor.py:3964-3966`). The skill shows the
  failing rows doctor printed and stops; it does not assume setup is missing.
  Visible.
- **MCP server not connected**: tool calls fail. The skill names `/mcp` and
  Reconnect, as `conexus/commands/setup.md` does. Visible.
- **Progress note unreadable or malformed**: the skill reports it and offers
  `reset`, which acts only on lines that parse and pass the cleanup guards;
  it never guesses which lessons are done. Visible.
- **A `created:` line missing after a crash**: `cleanup` cannot see that one
  thing. The sandbox names make it findable by hand (`nx memory list --project
  tutorial-scratch`, `nx collection list`), and the skill's `cleanup` report
  lists these commands. Silent until checked; recoverable.
- **Mail claimed by the drain hook first**: lesson 4's or 5's `tuple_in`
  returns nothing. Lesson 4's Check accepts the drain hook's rendering as a
  pass; lesson 5's Check reports the reply mail as already consumed. Visible.
- **Temporary repository gone on resume** (after `cleanup` or a reboot that
  cleared the OS temporary location): lesson 7 or 8 finds `sandbox_dir:`
  pointing at nothing and re-creates the repository as lesson 6 does.
  Visible.
- **No channel flag**: a second session's mail appears only at the next
  prompt. The lesson says so before the send. Visible.
- **Lesson file not found** (a broken install or path): the Read fails; the
  skill names the missing file and stops. Visible.

## Implementation Plan

### Prerequisites

- [ ] All Critical Assumptions verified or decided (the two found false while
  drafting are decided in Critical Assumptions; the rest are checked by the
  spikes named there)
- [ ] RDR accepted by Sam

### Minimum Viable Validation

Lesson 1 and the paste prompt, tried on a clean account: a macOS user account
(or a fresh home directory) with Claude Code and no nexus. Before the release
no tag carries the skill, so the plugin is loaded from a local directory of
the worktree. Paste the prompt once with no plugin (expect: the install-guide
pointer and a stop); add the plugin and paste it again (expect:
`/conexus:setup`, its one question, the reconnect instruction, then lesson 1);
finish lesson 1 (expect: a pass, a progress note in project `tutorial`); run
`/conexus:tutorial cleanup` and `reset` (expect: no `tutorial` or
`tutorial-scratch` project left, no sandbox directory). Record the transcript
in T2.

o33 and this MVV cover lesson 1 only, and the drift test checks names only.
So, before the release, one recorded hand run of every lesson, 7 and 8
included, then `cleanup`: each lesson's Check passes, each `created:` line's
thing is gone after `cleanup`, every Deeper link opens, and lesson 7's agents
made no T2, T3, bead, T1 or agent-memory write. Record that transcript in T2
as well.

### Phase 1: Code Implementation

#### Step 1: Skill skeleton and the read-a-lesson check

Write SKILL.md with the loop, the rules and the agent-delegating sections, and
a stub lesson 1. Install the plugin from the worktree in a throwaway session
and confirm the skill reads `${CLAUDE_PLUGIN_ROOT}/skills/tutorial/lessons/01-setup-and-tiers.md`.
Record the result against the Critical Assumption. In the same commit as the
skill directory, add `tutorial` under `standalone_skills` in
`conexus/registry.yaml` (`:342`), which
`tests/test_plugin_structure.py::test_every_skill_dir_has_registry_entry`
requires of every skill directory (`:1791-1797`), and update the skill count
in `conexus/README.md` (`tests/test_conexus_readme_counts.py:52-54` checks
it). The same commit also records the new files' context-budget baseline
with `scripts/context_budgets.py update-exceptions --allow-raise` and a
reason in the commit message, and lists the new plugin files in
`conexus/PENDING_RELEASE.md`, so these two push gates pass for each commit:
the push script runs "`scripts/context_budgets.py check`" always and "the
plugin release-drift ledger test ... for conexus/"
(`scripts/git-push-develop.sh:160-170`), and in its blocking mode that test
fails with "These plugin files differ from the pinned release tag but are
NOT declared in conexus/PENDING_RELEASE.md"
(`tests/test_plugin_release_drift_ledger.py:498-505`; "Plugin changes that
are not live yet must be DECLARED", `:3`). Later steps that add files
repeat both.

#### Step 2: The drift test first

Write `tests/test_tutorial_lessons.py` (shape, commands, tools, team-lesson
fixture, planted failures), in the lint bucket. It holds product checks only:
no link scan, no size check and no class-A wiring (Drift-control test,
Briefly Rejected). Its first live run, with the counts it examined and
skipped, is pasted into its bead before close (`AGENTS.md:82`). It fails
until the lessons exist.

#### Step 3: Lesson 1

Write lesson 1 to the format.

#### Step 4: Lessons 2 to 8

Before lesson 2's Undo is written, run `store_put` to the subject
`tutorial-scratch` and record the collection label `nx collection list` shows
for it, the label `nx collection delete` takes (Critical Assumptions). The
spike settles the label form only; whether a learner's sandbox collection
is Voyage-family depends on that learner's configuration, so lesson 2 reads
it at run time (the off-machine rule). Write
each lesson to the format and the plugin-text rule. Lesson 5 confirms the
answer record's title form from `nx ask show` before writing its Undo.

#### Step 5: Hold the release-bound edits

The registry entry and the README skill count landed in Step 1. The paste
prompt, the README's tutorial row and the website edits wait for the release
(Activation Step 4).

#### Step 6: Budget, ledger, review

Confirm the context-budget baseline and the `conexus/PENDING_RELEASE.md`
lines cover every new plugin file (each commit since Step 1 has added its
own). Review with `code-review-expert` and
`substantive-critic`, Ship when: every lesson passes the drift test, the MVV
transcript shows pass and a clean cleanup, the recorded hand run of every
lesson shows each Check passing and a clean cleanup, and no lesson carries a
nexus-only name.

### Phase 2: Operational Activation

#### Activation Step 1: Evals

Add p15, n06 and o33 under `conexus/evals/` and the README table.

#### Activation Step 2: Prove the o33 stand-ins

Confirm o33 runs with a stub `nx` and the nexus stand-ins and grades the
progress write; record the run's cost beside the other cases.

#### Activation Step 3: Release

The skill ships in the next conexus release after acceptance (Sam cuts it).
Run the MVV again on the installed release.

#### Activation Step 4: Website and README, after the release

Add the paste prompt box and the "Next" link to `web/getting-started.html`,
through the site-page skill's review gate; add a link to that box and a
tutorial row to `conexus/README.md`. These land only after the release, since
`pages.yml` publishes `web/` from develop (Website changes). Before any lesson
shows a duration, time each lesson on a fresh install.

### Day 2 Operations

| Resource | List | Info | Delete | Verify | Backup |
| --- | --- | --- | --- | --- | --- |
| T2 project `tutorial`, note `progress-<identity id>` or `progress` | In scope: `nx memory list --project tutorial` | `nx memory get` | In scope: `/conexus:tutorial reset`, by exact title | the skill reads it each run | N/A: learner state |
| T2 project `tutorial-scratch` | In scope | In scope | In scope: `cleanup`, by exact title from the `created: memory` lines only | lesson 2 Check | N/A |
| T3 sandbox collection | In scope: `nx collection list` | `nx collection info` | In scope: `cleanup`, with a yes | lesson 2 Check | N/A |
| T2 `threads/tutorial-board-<session id>`, `asks` answer record | In scope | `nx ask show` | In scope: lesson 5 Undo; `cleanup` through the `memory` and `asks-record` lines, with `--yes` | lesson 5 Check | N/A |
| Temporary directory and its worktree | `dir` and `worktree` lines in the progress note | N/A | In scope: lesson 8 Undo or `cleanup`, under the cleanup guards | N/A | N/A |
| Mailbox rows (lesson 4 send, lesson 5 reply) | `mail` lines in the progress note | N/A | Not possible: consumed by the lesson's `tuple_ack` or the drain hook, else expire in 7 days | lesson 4 and 5 Checks | N/A |

Watch item: lesson 5 finds and writes a board entry by its `session:` line.
The board convention keeps that line until RDR-253 Phase 2 drops it in favour
of the `identity:` line (inferred, not read, when); the drift test checks
names only and will not see that change, so lesson 5 is re-read whenever
RDR-253 Phase 2 lands.

### New Dependencies

None.

## Test Plan

- **Scenario**: a lesson names `nx memory remove` (a command that does not
  exist) — **Verify**: the drift test fails naming the file and the command.
- **Scenario**: a lesson names a nexus MCP tool that is not registered —
  **Verify**: the drift test fails.
- **Scenario**: a lesson lacks its Undo heading, or its headings are out of
  the Do, Check, Why, Undo, Deeper order — **Verify**: the shape check fails.
- **Scenario**: a lesson grows past about 4,000 bytes — **Verify**:
  `scripts/context_budgets.py` reports the growth; nothing fails unless the
  budget total passes 850,000 bytes.
- **Scenario**: a lesson body contains a bead id or a person's name —
  **Verify**: the existing skills scan in `tests/test_user_wording_lexicon.py`
  fails.
- **Scenario**: "teach me nexus" — **Verify**: p15 loads `tutorial`.
- **Scenario**: "how do I search my notes with nexus?" — **Verify**: n06,
  `tutorial` stays silent.
- **Scenario**: `/conexus:tutorial` on a scaffolded project — **Verify**: o33
  passes: doctor and settings ran, pass stated, progress written.
- **Scenario**: a seat holder stops after lesson 2, then `/clear`s or starts
  a new session holding the same seat, and runs `/conexus:tutorial` —
  **Verify** (by hand): `nx identity show` reports the seat, the skill finds
  `progress-<identity id>`, offers lesson 3, and never reads `progress`.
- **Scenario**: a seat holder whose `progress-<identity id>` does not exist
  while a `progress` note does — **Verify** (by hand): the skill starts at
  lesson 1 under `progress-<identity id>` and does not read or adopt
  `progress`.
- **Scenario**: a learner without a seat (an ephemeral identity) stops after
  lesson 2, starts a new session, runs `/conexus:tutorial` — **Verify** (by
  hand): `nx identity show` reports a non-seat kind, the skill finds
  `progress`, and offers lesson 3.
- **Scenario**: lesson 1 in managed-cloud mode without a seat — **Verify**
  (by hand): before the up-front yes, the lesson tells the learner the
  progress note `progress` may be shared across the tenant.
- **Scenario**: a first start in managed-cloud mode — **Verify** (by hand,
  from the command log): `nx doctor`, then the mode, then `nx identity show`
  and one T2 read of the progress note by exact title, which finds nothing,
  then the up-front yes, then the first write (the note, with `mode:`,
  `yes: managed-cloud` and `session:`); no other T2 read and no write
  happens before the yes.
- **Scenario**: a resume in managed-cloud mode with `yes: managed-cloud` in
  the note — **Verify** (by hand): the same order, no yes is asked, and a
  new `session:` line is appended after the lookup.
- **Scenario**: a resume in local keyed mode with `yes: local-keyed` in the
  note — **Verify** (by hand): no yes is asked. With `yes: bogus` instead,
  the yes is asked as if none were recorded.
- **Scenario**: a learner who used the tutorial in a local mode switches to
  managed cloud and resumes — **Verify** (by hand): the lookup in the new
  store finds nothing, the skill says it starts fresh there and that the
  local note was not moved, then asks the up-front yes.
- **Scenario**: lesson 1 in local keyed mode, the learner declines the
  up-front yes — **Verify** (by hand): nothing is written for the decline,
  the tutorial goes on, lesson 2 skips its T3 steps when the sandbox
  collection's model (from `nx collection list`) is Voyage-family, and the
  yes is asked again at the next start.
- **Scenario**: run lessons 1 to 8, then `cleanup` — **Verify** (by hand, the
  recorded run): no title a `created: memory` line named remains in
  `tutorial-scratch`, the sandbox collection is gone after a yes,
  `threads/tutorial-board-<session id>` and its `asks` answer record are gone, the reply
  mail was consumed, the worktree and the temporary directory are gone, lesson
  7's agents made no T2, T3, bead, T1 or agent-memory write, and the progress
  note lists only `mail` lines, reported as consumed or expiring.
- **Scenario**: finish lesson 6, run `cleanup`, then resume — **Verify** (by
  hand): lesson 7 finds `sandbox_dir:` pointing at nothing, re-creates the
  temporary repository, rewrites `sandbox_dir:`, adds a new `created: dir`
  line (`cleanup` removed the old one), and runs there, never in the
  learner's repository.
- **Scenario**: a progress note whose `created: dir` line names a path outside
  the OS temporary location, or without the `tutorial-sandbox-` prefix —
  **Verify** (by hand): `cleanup` reports the line and removes nothing.
- **Scenario**: a progress note whose `created: memory` line names a project
  or title form outside its kind (say `memory notes/plan`, or a
  `tutorial-scratch` title without a session-id prefix) — **Verify** (by
  hand): `cleanup` reports the line as outside its bound and deletes nothing
  for it.
- **Scenario**: lesson 2's Undo with other notes already in
  `tutorial-scratch` — **Verify** (by hand): only the title its `created:
  memory` line names is deleted; the other notes remain.
- **Scenario**: lesson 1 in managed-cloud mode, the learner declines the
  up-front yes — **Verify** (by hand): the tutorial says it cannot run
  without those writes, stops, and no progress note or other T1, T2 or T3
  entry exists.
- **Scenario**: lessons 2 and 5 in managed-cloud mode after the up-front yes
  — **Verify** (by hand): no further yes is asked for T1 puts, T2 writes,
  catalog or T3 writes, mail or searches (all covered by the up-front yes);
  lesson 2's Check gets its T1 entry by id and searches T2 by project
  `tutorial-scratch` and T3 by the sandbox collection; lesson 5 writes
  `threads/tutorial-board-<session id>`, not a shared title.
- **Scenario**: a progress note with no `mode:` line, or `mode: bogus` —
  **Verify** (by hand): the skill treats it as managed cloud, re-reads the
  mode, and updates the line only after the yes, before the next lesson.
- **Scenario**: lesson 2 run twice with two different confirmed labels, then
  a third time with the first label again — **Verify** (by hand): the note
  has two `sandbox_label:` lines, not three, and `cleanup` deletes both
  collections, each after its own count and yes.
- **Scenario**: a progress note with a `created: memory` line whose title
  carries a lower-case UUID that is on none of the note's `session:` lines
  (hand-edit one line to a fresh UUID), or an id that is not a lower-case
  UUID — **Verify** (by hand): `cleanup` reports it as outside its bound and
  deletes nothing for it; a well-formed line whose id is on an earlier
  `session:` line is deleted.
- **Scenario**: lesson 4 when another message already waits in the
  learner's mailbox — **Verify** (by hand): if `tuple_in` returns it, the
  lesson hands it back with `tuple_release` and does not ack it; the
  message is still there after the lesson.
- **Scenario**: lesson 6 with a user file that sets `subagent_git` to
  `strict` — **Verify** (by hand): `nx settings show` names the user file as
  the source of `strict`, beside the project file's `target`.
- **Scenario**: a repository with `.nexus/tutorial/02-bad.md` missing Check —
  **Verify**: the fixture check (drift test item 6) reports it skipped, and by
  hand it is listed as skipped, not run.
- **Scenario**: lesson 5 when the learner's session already has a board entry,
  with or without an ask — **Verify** (by hand): the lesson finds it by its
  `session:` line, walks it read-only and writes nothing.
- **Scenario**: lesson 4 without the channel flag — **Verify** (by hand): the
  message is claimed or shown at the next prompt, and the lesson passes.

## Validation

### Testing Strategy

1. **Scenario**: the drift test and shape checks in the lint bucket, each with
   a planted failure.
   **Expected**: all pass on the shipped lessons; each planted command and
   tool failure fails. The drift test is name-level only (Drift-control
   test).
2. **Scenario**: p15, n06 and o33, three runs each.
   **Expected**: p15 and n06 pass 3 of 3; o33 passes at least 2 of 3 (a bar
   this RDR sets; a model-run outcome case can vary run to run).
3. **Scenario**: the Minimum Viable Validation on a clean account, before and
   after release.
   **Expected**: as stated under Minimum Viable Validation.
4. **Scenario**: the context budget after the new files.
   **Expected**: total about 784,544 bytes at the planned sizes, below the
   budget's 850,000-byte alarm.
5. **Scenario**: one recorded hand run of all eight lessons and `cleanup`,
   before the release.
   **Expected**: as stated under Minimum Viable Validation; transcript in T2.

### Performance Expectations

The context the skill adds typically grows with the lessons read: SKILL.md plus one
lesson, about 10,000 bytes at the planned sizes, at lesson 1, up to about 38,000
bytes by lesson 8. The inline alternative loads about 38,000 bytes from the
first turn. No other performance claim is made.

## Finalization Gate

### Contradiction Check

Two facts read during drafting did not fit the brief as written. D6's rule that
every link resolves under `web/` cannot hold for lesson 6's settings
precedence, which has no `web/` page. D4's "never the learner's real projects"
cannot hold for lesson 5, because `nx ask` reads only `threads` and writes only
to `asks`. The author decided both (Critical Assumptions): links may also point
at a `docs/` file on GitHub, and D4's "sandbox names only" gives way to the
sandbox rule, stated once in Critical Assumptions.

Gate round 1 found four more, now resolved. The "never the learner's real
projects" rule was also false for lessons 1 and 7 and for the mail rows of
lessons 4 and 5 (262-research-14, -15); the census and the sandbox rule are
in Critical Assumptions, and gate round 2 brought D4, Approach, Consequences
and the Problem Statement lead into line with it. Gap 2 said the working-well topics were taught only in
maintainer text, which `web/how-agents-ship.html` and `web/coordination.html`
contradict; Gaps 1 and 2 now say what is missing is practice, and each lesson
says what it adds over its Deeper page. Cleanup was defined twice, as "run
each lesson's undo" and as "walk the `created:` lines"; it is now the typed
`created:` ledger alone. The plan to extend the wording lexicon to lesson
bodies rested on a false premise, since the existing skills scan already reads
every file under `conexus/skills/` (`tests/test_user_wording_lexicon.py:502-523`);
the extension is dropped.

One recorded finding is corrected in place: 262-research-2 and
`docs/README.md:6` call the getting-started page twelve lessons, and it has
seven numbered lessons and an appendix; the README line is not changed by this
RDR. The paste prompt adds an install-guide pointer for a Claude Code without
the plugin, which D3 did not spell out; it adds no install commands and so
keeps D3. Two consults after gate round 1 (262-research-17) led the author to
revise three decisions, each marked under Background: D3 (one paste-prompt
copy, linked from the README), D4 (do, check, then why) and D6 (product
checks only). Gate round 3 found that the round-2 plan for D6, a report-mode
link scan and a byte alarm line, was not supported by the RDR-258 rule (h) it
cited: the link scan's own text called its incident "hypothetical until one
occurs", and the census figure it leaned on came from `docs_reference_rot`,
a check of commit, bead and RDR ids in `docs/`, not of lesson links; the
byte alarm duplicated `scripts/context_budgets.py` and added a number only
Sam could set (262-gate-critique-2026-12-02-r3). Both
are dropped (Briefly Rejected), so no alarm line or check owner is left to
decide at accept. No other contradiction found between research findings,
design principles and the proposed solution.

### Assumption Verification

Seven critical assumptions. One is verified by source search (lesson files
count toward the budget). Two were found false as stated and are decided in
Critical Assumptions (website as the only depth source; no real projects).
One rests on documented patterns from other tutorials (262-research-13) and is
tested for a model-run tutorial by the MVV. Three are checked by spikes in Phase 1
Step 1, Phase 1 Step 4 (the `store_put` collection label form only; the
collection's embedding family is read at run time) and Activation Step
2 before the work that depends on them.

#### API Verification

| API Call | Library | Verification |
| --- | --- | --- |
| `nx memory delete --project <p> --title <t> --yes` (prompts without `--yes`; the design never uses `--all`) | nexus | Source Search (`memory.py:302-307`, `:366-370`) |
| `nx scratch delete <id>`, `nx scratch clear`; MCP `scratch` action `delete` | nexus | Source Search (`scratch.py:285`, `:307`; `core.py:8449`, `:8453`) |
| `nx collection delete <label> --yes` (prompts without it) | nexus | Source Search (`collection.py:566-572`; `_collection_delete.py:88-90`) |
| `nx settings show` prints value and source | nexus | Docs and Source Search (`docs/settings.md:5`, `settings_cmd.py:88`, `:92`) |
| `nx ask list / show / answer`; `threads` and `asks` projects | nexus | Source Search (`ask.py:47-48`, `:515`, `:664`, `:863`) |
| `nx ask answer <ref> <reply> --expect <version> --via mediator --user-words <words>`; `--via cli` needs a TTY; one session in two entries is refused | nexus | Source Search (`ask.py:866-870`, `:933`, `:939`, `:911`) |
| `mailbox_send`; `tuple_in(subspace, keys_pattern, claimant, lease_s, timeout_s=0)` then `tuple_ack(claim_id, claimant)` | nexus MCP | Docs (`docs/tuple-space.md`); Source Search (`core.py:9384-9409`, `:9485-9499`) |
| `store_put` subject and the collection label it makes | nexus MCP | Spike at Phase 1 Step 4 (label form only) |
| the sandbox collection's embedding model at run time | nexus | Source Search (`collection.py:97` "MODEL" column, `:334` "Index model:"); that a Voyage-family name starts with `voyage` is inferred, not read |
| `scratch` search takes a query only; `get` by id; `tuple_release` | nexus MCP | Source Search (`core.py:8451-8453`, `:8513`, `:9605-9612`) |
| `${CLAUDE_PLUGIN_ROOT}` in skill text | Claude Code | Lint docstring; Spike at Phase 1 Step 1 |
| eval stand-ins plus stub `nx` | `claude plugin eval` | Spike at Activation Step 2 |

### Scope Verification

The Minimum Viable Validation (lesson 1 and the paste prompt on a clean
account) is in scope and runs at the end of Phase 1 and again after release.
It is not deferred.

### Cross-Cutting Concerns

- **Versioning**: plugin-only change; ships in the next conexus release after
  acceptance. The lessons name commands present in today's CLI; the drift test
  keeps them current.
- **Build tool compatibility**: N/A.
- **Licensing**: N/A; plugin markdown carries no headers.
- **Deployment model**: the plugin release; the website's paste prompt (through
  the site-page review gate) and the README's link to it land after it, because `pages.yml` publishes `web/` from
  develop (`.github/workflows/pages.yml:3`, `:28`).
- **IDE compatibility**: N/A.
- **Hosts**: lesson 1 stops on a host without the Bash tool (Claude Desktop or
  Cowork; inferred, not read) and says the tutorial needs Claude Code. The
  sandbox directory comes from the OS temporary location, not a fixed POSIX
  path (inferred, not read, that this covers Windows); the `dir` guard
  compares resolved real paths, since on macOS the temporary location is a
  symbolic link (inferred, not read). Claude Code may prompt the learner to
  allow commands on the temporary path (inferred, not read); lesson 6 says so
  first.
- **Storage mode**: lesson 1 records local default, local keyed or managed
  cloud (`docs/privacy-policy.md:52-60`) without printing any key, treats a
  missing or unknown mode as managed cloud, and re-reads it at every start or
  resume in the loop's order (SKILL.md body, the loop): `nx doctor`, the
  mode, then `nx identity show` and the note lookup by exact title (the only
  reads before the yes), then the yes, then any write. Off-machine writes
  and reads follow the off-machine rule (SKILL rules): one up-front yes in
  either non-default mode (a decline writes nothing; it stops the tutorial
  in managed cloud and skips the Voyage-family T3 steps in local keyed
  mode), recorded as `yes: <mode>` once given, and a separate yes for each
  paid step. A switch from a local mode to managed cloud finds no note in
  the new store, and the tutorial starts fresh there; nothing is migrated. In managed cloud the mint token is "a token bound to one tenant"
  (`docs/configuration.md:50-51`); whether T2 names are shared across a
  tenant is inferred, not read, so the board entry and `tutorial-scratch`
  titles carry the learner's session id, the progress note carries the
  learner's identity id when the learner holds a named seat, and no delete
  ever removes a whole project.
- **Incremental adoption**: opt-in; nothing runs unless the user starts the
  tutorial. Team lessons are opt-in per repository.
- **Secret/credential lifecycle**: no lesson asks for, shows or stores a
  token or key; setup's own page handles credentials (RDR-228).
- **Memory management**: N/A; context cost is stated under Byte cost.

### Proportionality

The change is one skill, eight lesson files, a test, three evals and two
website and README edits. The lesson table and the sandbox table carry most of
the length; both are what an implementer needs to write the lessons without
guessing. Nothing to trim before locking.

## References

- T2 `nexus_rdr/262-research-1` to `262-research-23` (23: the accept-route
  residuals, incl. the ephemeral-identity wording; 22: the final fix
  round's sources, correcting 21's "survive" to seats only; 21: the
  progress-note key; 20: the last fix round's sources; 14 to 16: the census of
  every lesson's writes and the command facts, after gate round 1, with 14's
  `repos.json` write attribution superseded by 19; 17: the course and site
  consults; 18: the facts for the gate round 2 fixes, its `settings_cmd.py`
  line corrected by 19; 19: the gate round 3 residuals); T2
  `nexus/sam-ruling-rdr262-fix-all-2026-12-02`,
  `nexus/sam-ruling-rdr262-fix-residuals-2026-12-02`; T2
  `nexus_course/section-plan-v2`, `section-plan-v3`,
  `story-stored-but-not-findable`, `test-repo-parcel-lab`; T2
  `nexus/sam-ruling-tutorial-rdr-2026-12-02`; bead nexus-c3y18.
- `web/getting-started.html`, `web/index.html` ("Add the plugin"),
  `web/coordination.html`, `web/how-agents-ship.html`.
- `docs/README.md:5-7`; `AGENTS.md:84`, `:135`;
  `docs/rdr/rdr-253-session-identity.md:5`, `:292`, `:472`, `:478`, `:479`,
  `:1083-1084`; `src/nexus/identity/ops.py:347-349`;
  `.claude/skills/site-page/link_audit.py:2`, `:78`;
  `scripts/git-push-develop.sh:160-170`;
  `tests/test_plugin_release_drift_ledger.py:3`, `:498-505`;
  `docs/privacy-policy.md:44`, `:59`; `docs/configuration.md:49`;
  `src/nexus/commands/ask.py:900`; `docs/settings.md:5`, `:56`,
  `:118-130`; `docs/tuple-space.md:157`, `:325-347`, `:360`, `:382`;
  `docs/privacy-policy.md:43`, `:45`, `:52-60`; `docs/configuration.md:50-51`;
  `docs/tuple-space.md:177`; `AGENTS.md:103`; `docs/contributing.md:307`.
- `scripts/context_budgets.py:49`, `:83-87`; `tests/fixtures/context-budgets.txt:3`, `:6`.
- `conexus/skills/writing-nx-skills/SKILL.md`; `conexus/skills/asks/SKILL.md`;
  `conexus/commands/setup.md`; `conexus/evals/README.md`;
  `conexus/PENDING_RELEASE.md`; `conexus/README.md`;
  `conexus/agents/substantive-critic.md:37`, `conexus/agents/code-review-expert.md:103`.
- `src/nexus/commands/ask.py:47-48`, `:56`, `:123`, `:181-209`, `:277-279`,
  `:866-948`, `:983`, `:1015-1026`; `memory.py:302-307`, `:341-344`;
  `scratch.py:285`, `:307`; `store.py:739`; `collection.py:566-572`;
  `_collection_delete.py:88-90`; `index.py:236-243`; `doctor.py:3964-3973`;
  `doctor.py:3943`; `settings_cmd.py:88`, `:92`;
  `src/nexus/console/threads.py:863-874`;
  `src/nexus/mcp/core.py:6404-6405`, `:9384-9409`, `:9485-9499`;
  `src/nexus/hooks/subagent_start.py:212-216`, `:227`, `:238`;
  `src/nexus/mcp/core.py:8451-8453`, `:8513`, `:9605-9612`;
  `src/nexus/commands/collection.py:97`, `:334`;
  `src/nexus/hooks/subagent_stop_t1_nudge.py:3`, `:23-27`;
  `src/nexus/hooks/__init__.py:354`;
  `src/nexus/mcp/_first_run.py:15-26`; `pyproject.toml:279-280`;
  `.github/workflows/pages.yml:3`, `:28`; `conexus/registry.yaml:342`;
  `docs/agents/t1-sub-agent-contract.md:15`; `docs/settings.md:12`, `:122`.
- `tests/test_cli_reference_coverage.py`, `tests/test_conexus_readme_counts.py`,
  `tests/test_user_wording_lexicon.py`,
  `tests/test_plugin_text_operator_records_lint.py`,
  `tests/test_plugin_markdown_paths_lint.py`,
  `tests/test_plugin_structure.py:1791-1797`,
  `tests/test_plugin_structure.py:543-555`,
  `tests/test_doc_skill_decay_lint.py:64-65`, `:101-103`.
- `AGENTS.md:82`; `.claude/skills/site-page/SKILL.md:61-63`;
  `docs/rdr/rdr-258-test-apparatus-costs-more-than-it-protects.md:473-480`.
- RDR-126, RDR-144, RDR-174, RDR-228 (`:1308-1315`), RDR-245, RDR-253,
  RDR-258, RDR-259, RDR-260, RDR-261.

## Revision History

- 2026-12-02: Created.
- 2026-12-02: Gate round 1 — BLOCKED (1 Critical, 7 Significant, 1 ship-blocker(s)); blob `8df6e52f0fc0`; critique `nexus_rdr/262-gate-critique-2026-12-02-r1`.
- 2026-12-02: Gate round 2 — PASSED (0 Critical, 4 Significant, 0 ship-blocker(s)); blob `15a728530078`; critique `nexus_rdr/262-gate-critique-2026-12-02-r2`.
- 2026-12-02: Gate round 3 — PASSED (0 Critical, 2 Significant, 0 ship-blocker(s)); blob `997a471619e2`; critique `nexus_rdr/262-gate-critique-2026-12-02-r3`.
- 2026-12-03: Accepted by Sam (T2 `nexus/sam-ruling-rdr262-accept-2026-12-03`). Residual dispositions: S-E and S-F fixed at `066e9df035` (fix check `262-fix-check-565fa4eda0c2`), follow-ups `04b08d1a7d` and `9c94823a48`; the four fix-check `2c6cf1fa6314` residuals fixed at `93fc03fec0` (fix check `262-fix-check-896153ab3264`, PASS 3/3); the shared no-seat managed-cloud progress note left open as a risk Sam accepted, carried to the implementation beads under `nexus-c3y18`.
