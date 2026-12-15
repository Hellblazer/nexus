---
title: "Trimming subagent start-up context: nexus-only agent copies without CLAUDE.md, a project-named rules file, and agent bodies cut to their role"
id: RDR-261
type: Technical Debt
status: closed
closed_date: 2026-12-09
priority: medium
author: Hal Hildebrand
reviewed-by: self
created: 2026-11-29
accepted_date: 2026-11-29
related_issues: []
related: [RDR-143, RDR-258, RDR-259, RDR-260]
---

# RDR-261: Trimming subagent start-up context

> Revise during planning; lock at implementation.
> If wrong, abandon code and iterate RDR.
> Prose: see REGISTER.md beside this template. Write for a smart reader who
> may not know the jargon; define terms on first use; simplified, never
> simplistic.

Terms. A **subagent** is a Claude instance a session starts through the Agent
tool; its **first turn** is the prompt it sees before it does anything, and
its **start-up context** is everything in that prompt. **conexus** is the
Claude Code plugin this repository ships; its **agent definitions** are the
markdown files under `conexus/agents/`, and an agent's **body** is the text
below the file's frontmatter, which becomes the subagent's system prompt. A
**project agent** is an agent definition in a repository's own
`.claude/agents/` directory; Claude Code offers it beside the plugin's.
**CLAUDE.md** is the instruction file Claude Code loads into every session and
subagent: the user's `~/.claude/CLAUDE.md` and the project's (in nexus,
`CLAUDE.md` is a symlink to `AGENTS.md`). **MEMORY.md** is the user's auto
memory index for a project, which Claude Code loads as an attachment of type
`AutoMem`. **`omitClaudeMd: true`** is an agent frontmatter key that tells
Claude Code not to load CLAUDE.md into that agent. The **SubagentStart hook**
is the conexus hook that runs when a subagent starts and adds text to its
first turn through a string field called `additionalContext`
(`src/nexus/hooks/subagent_start.py`, shipped in the PyPI package, not the
plugin). A **provenance label** is the line RDR-259 puts before any text a
setting supplies, naming the setting and the file it came from. A
**read-only agent** is one that reviews, analyses or validates and does not
write product code. A **gate record** is the T2 record a reviewer writes for a
review round, built by the `gate_record` procedure; **Ship-when** is the line
in a reviewer's brief that states the acceptance bar. **The eval suite** is
`conexus/evals/`, 25 cases run by `claude plugin eval`; a **stand-in** is a
file in the suite's `mocks/` directory that the eval runner serves in place of
a plugin MCP server's tool; an **agent-outcome case** is an eval case whose
graders read what a dispatched agent hands back.

## Problem Statement

Every subagent nexus dispatches starts with about 80k tokens of context, and
most of it is text the subagent's job does not use. A reviewer reads all of
Sam's personal CLAUDE.md, all of AGENTS.md, the auto memory index, a 30 KB
skill listing and a 19-27 KB agent body, much of it protocol copied into
every other agent body. The audit counted 1,235 subagent runs in under ten
days, so this cost repeats on every review round.

### Enumerated gaps to close

#### Gap 1: Read-only agents load instruction files written for the main session

A reviewer's first turn carries ~/.claude/CLAUDE.md (21.9 KB), AGENTS.md
(25.5 KB) and MEMORY.md (5.9 KB), 54.6 to 55.1 KB in all (research 6). Most
of that text is for the session that runs the work: the threads board, push
procedure, release rules, the ask format. A reviewer applies a part of it:
the coding conventions, the hot rules a diff can break, a few personal rules,
and, for an agent that runs tests, the run-safety rules (Appendix B walks
every rule). Today there is no way to give a reviewer that part without the
rest.

#### Gap 2: Agent bodies repeat the same protocol text

The five read-only agent bodies are 18.6 to 27.0 KB each. Under the
shared-protocol headings (Pre-flight, Post-flight, Relay Reception, Context
Protocol, Tool Reference, Beads, Persistence, Recommended Next Step,
Relationship) sit 9.3 to 18.6 KB of each (research 3). That figure is an upper
bound on what can move: some of the text under those headings is
agent-specific (the reviewers' gate-record and memory paragraph, research 12;
each agent's own Next Step target, research 14; codebase-deep-analyzer's role
text under Relay Reception). The rest is near-identical across all ten agents
and repeats what the SubagentStart hook already injects (research 4).

*Superseded at close (2026-12-02).* The reasoning above is kept as the
record of what was believed. Two parts of it did not hold. First, the hook
did not already inject the tier-read order for every type: it skips the
storage blocks for the code-review and code-nav types (research 4), so for
code-review-expert and codebase-deep-analyzer the order was in the body and
nowhere in the hook before the cut (substantive-critic and test-validator
got it from the hook's storage block). Second, moving the protocol to the hook alone lowered the agents' own
tier reads (the close finding, Phase 2, "What the close found"). The
start-of-work reads line is therefore repeated on purpose at the top of
each of the ten bodies (8.5.15), and the protocol now has several homes:
those ten lines, the hook's protocol block and its T1 lines, and
`CONTEXT_PROTOCOL.md`.

#### Gap 3: The trim must not lose a rule a reviewer applies

Dropping CLAUDE.md from a reviewer drops the project rules it checks a diff
against, such as "no new SQLite" (AGENTS.md, hot rule at line 73, where a
violation is a Critical in review). Agent frontmatter in the plugin reaches
every install (research 10), and a hook cannot hand a large file back
reliably: Claude Code caps each hook string at 10,000 characters and replaces
a longer one with a file path and a 2,000-character preview it does not ask
Claude to read (research 17). A cut is only safe if every rule a reviewer
applies still reaches it, inside that cap, and if the cut is measured by what
the agents do, not by bytes.

## Relationship to Prior RDRs

Searched the RDR index for: subagent, context, preamble, agent body,
CLAUDE.md, SubagentStart, settings, audience, lockstep.

| Prior RDR | Relationship | What it means for this one |
| --- | --- | --- |
| RDR-259 (closed) | Origin | It made `.nexus/project.json` the place a project turns on plugin behaviour, with the rule that a hook's text reaches every user unless a setting turns it on. The rules file is two new project settings in its table (`_audience.SETTINGS`, in both copies of `_audience.py`), declared in `tests/plugin-audience.yaml`. Its rationale still holds and binds this design. |
| RDR-258 (accepted) | Precedent | Its rule (h): a new accounting check (ratchet, ceiling, census, text pin) lands in report mode with an owner. This RDR adds one check that fails instead, the drift test on the generated agent copies, under Sam's narrowing of rule (h) for that test (T2 `nexus/sam-ruling-rdr261-scope-agentsmd-drift-2026-11-29`, item 3; research 19); it is named as such where it is specified. |
| RDR-260 (accepted on develop, commit dc27e18f73) | Adjacent | The subagent git guard by resolved target. No shared code. Sam's accept ruling 4 puts RDR-260 Phase 1 and this RDR's hook plus body cuts in one combined conexus release; see Activation Step 1. |
| RDR-215 | Precedent | It ported the SubagentStart hook to Python; the module docstring's "move, do not rewrite" rule governs any edit to its classification regexes. |
| RDR-143 | Precedent | The plugin and CLI version lockstep. An upgrade takes effect the next session (research 10), so the first session after an update runs the new agent files against the old hook. |

## Context

### Background

The process-effectiveness audit of 2026-11-29 (T2
`nexus/process-effectiveness-audit-2026-11-29`) estimated the subagent
preamble at 84 KB and about 21k tokens. The planner re-measured three
transcripts and found the audit low: the first turn is 78.3k to 83.3k tokens,
because the audit left out the skill listing, the deferred-tool list, the
harness prompt and the tool schemas (research 6). The SubagentStart hook's
share is about 7 KB, so trimming the hook alone cannot fix this. The
frontmatter key `omitClaudeMd` can stop CLAUDE.md, and a probe on
2026-11-29 showed it works for a plugin agent (research 1).

Sam ruled on the process-fixes asks on 2026-11-29 (T2
`nexus/sam-ruling-process-fixes-2026-11-29`):

- Item 5: this RDR gets one epic bead plus one child bead per phase at
  accept, as RDR-258 did (a burn-down exception). This draft creates no beads.
- Item 7: `omitClaudeMd` on the five read-only conexus agents
  (code-review-expert, substantive-critic, deep-analyst,
  codebase-deep-analyzer, test-validator), with the SubagentStart hook
  injecting a short rules file nexus names, including the personal rules from
  ~/.claude/CLAUDE.md that reviewers apply.
- Item 8: run the full 25-case eval suite before and after the agent-body
  cuts (option 2, not the planner's recommendation).

Item 7 left open what happens to plugin users outside nexus, whose reviewers
would lose their CLAUDE.md (round 1 gate critique, C1). Sam first chose a
fallback that would inject the project's and the user's CLAUDE.md through the
hook (research 15, 16). The 10,000-character cap on a hook string makes that
fallback unworkable: nexus's two files alone, AGENTS.md (25,825 B) and
~/.claude/CLAUDE.md (21,890 B), are 47.7 KB (research 17; `wc -c` on
2026-11-29).
Sam then ruled option 3 (T2 `nexus/sam-ruling-rdr261-c1-nexus-only-copies-2026-11-29`,
which supersedes the two earlier records): the plugin's agents keep their
frontmatter, with no `omitClaudeMd`; nexus keeps generated copies of the five
read-only agents in its own `.claude/agents/`, with `omitClaudeMd` set, built
by a script from the plugin files and held to them by a test that fails on
drift; nexus's dispatch guidance uses the copies; the SubagentStart hook
injects nexus's rules file to them; and there is no CLAUDE.md fallback.

On this design Sam then decided three more points (T2
`nexus/sam-ruling-rdr261-scope-agentsmd-drift-2026-11-29`, each option (a);
research 19):

1. The agent-body cuts and the shared `_AGENT_PROTOCOL` block ship in the
   plugin to every user; `omitClaudeMd` goes only in nexus's generated
   `.claude/agents/nexus-*` copies.
2. The AGENTS.md hot-rule line naming the `nexus-*` agents is approved as
   part of this RDR; accepting the RDR covers that AGENTS.md edit, which
   lands in the nexus commit after the release is installed.
3. The drift test on the generated copies fails CI, not report mode: it
   compares the agent text nexus's reviewers run, not a counted quantity, and
   needs no re-baselining. This is a narrowing of RDR-258 rule (h), cited to
   that record.

### Technical Environment

- Claude Code 2.1.332 on the laptop. `omitClaudeMd` needs 2.1.271 or later
  (research 7, verified in Phase 0 Step 1: the changelog adds it under
  2.1.271, and client 2.1.270 ignores the key without error).
- The SubagentStart hook is an `mcp_tool` hook served by the conexus MCP
  server (`conexus/hooks/hooks.json`), so its code ships with the `conexus`
  PyPI package. Agent definitions and the plugin copy of `_audience.py`
  (`conexus/hooks/scripts/_audience.py`, byte-identical to the package copy,
  research 14) ship with the plugin. A change that needs both lands in a
  conexus release that carries both.
- Each hook string is capped at 10,000 characters, measured per string, with
  no setting to raise it (research 17). Phase 0 Step 2 measured the
  SubagentStart `mcp_tool` case: per string, with the threshold between 9,900
  and 10,500 characters. The conexus SubagentStart string is
  about 7.5 KB at its seeded worst case (research 9).
- Project settings are read by `_audience.py`: the `SETTINGS` table,
  `project_text` and `provenance_label` (research 4).
- One agent in this repository already uses the key:
  `prose-edit/agents/line-editor.md` (research 9).

## Research Findings

### Investigation

Sources: the 2026-11-29 probe (T2 `nexus/subagent-context-probe-2026-11-29`),
the eval baseline (T2 `nexus/conexus-evals-baseline-2026-11-29`), the plan
(T2 `nexus/process-fixes-plan-2026-11-29`, fix 3), the audit, the round 1 and
round 2 gate critiques (T2 `nexus_rdr/261-gate-critique-2026-11-29-r1`, `-r2`),
the Claude Code hooks reference, and a reading of `conexus/agents/*.md`,
`src/nexus/hooks/subagent_start.py`, both `_audience.py` copies,
`tests/plugin-audience.yaml`, the tests that read agent files,
`conexus/evals/` and its README at develop `cf57a36f81`.

#### Dependency Source Verification

| Dependency | Source Searched? | Key Findings |
| --- | --- | --- |
| Claude Code agent frontmatter (`omitClaudeMd`, `disallowedTools`) | Spike, docs | Works for a plugin agent at 2.1.332 (research 1); version floor 2.1.271 from the docs (research 7) |
| Claude Code hook output | Docs | 10,000 characters per string; over it, a file path and a 2,000-character preview (research 17) |
| Claude Code auto memory | Transcripts | Reaches nexus-cwd subagents, against the docs (research 2) |
| `_audience.py` (two copies) | Yes | `Setting` rows: key, kind, default, project, user, combine, failure, byte limit; the copies are byte-identical (research 4, 14) |
| `claude plugin eval` | Spike, README | Baseline run and command recorded (research 5); plugin MCP servers are served by stand-ins in `mocks/`, so the real hook does not run in an eval (research 11) |

### Key Discoveries

- **✅ Verified** (spike) — `omitClaudeMd: true` removes the CLAUDE.md
  instructions attachment (22,991 B) from a plugin agent; the skill listing
  (34,958 B), deferred tools and system prompt are unchanged. First-turn input
  tokens for code-review-expert in a throwaway directory: as-is 55,859;
  `omitClaudeMd` 47,449; Skill disallowed 46,611; both 36,606. One run per
  variant, Claude Code 2.1.332.
  *Source: T2 `nexus_rdr/261-research-1`.*
- **✅ Verified** (source search) — MEMORY.md reaches nexus-cwd subagents
  through the instructions attachment, type `AutoMem`: 40 of 40 recent nexus
  subagent transcripts carry it, which contradicts the sub-agents doc. The
  probe could not test whether `omitClaudeMd` also drops AutoMem or AGENTS.md
  in the nexus directory, because the throwaway directory has neither. Phase 0
  then showed both drop there (outcome O1).
  *Source: T2 `nexus_rdr/261-research-2`; T2
  `nexus/rdr261-phase0-probe-2026-11-29`.*
- **✅ Verified** (source search) — Body sizes (total / under shared-protocol
  headings / the rest), bytes: code-review-expert 24,794 / 15,080 / 9,714;
  substantive-critic 27,026 / 13,066 / 13,960; deep-analyst 21,439 / 14,092 /
  7,347; codebase-deep-analyzer 19,241 / 18,641 / 600; test-validator 18,614 /
  9,287 / 9,327. The middle figure is an upper bound on what moves (Gap 2).
  *Source: T2 `nexus_rdr/261-research-3`.*
- **✅ Verified** (source search) — The hook already injects the relay table,
  the Orchestration table, the storage-tier read order and the write-back rule
  (the storage blocks are skipped for code-review and code-nav types), about
  6.4 KB a dispatch. Every constant it injects is declared in
  `tests/plugin-audience.yaml`.
  *Source: T2 `nexus_rdr/261-research-4`.*
- **✅ Verified** (spike) — The eval baseline: score 0.968, pass rate 0.933,
  21 of 25 cases at 3 of 3, $18.82. Below 3 of 3: rdr-synthesis-ranking 0.83,
  asks-echo-before-send 0.75, asks-no-mediation 0.94,
  rdr-create-schema-decision 0.67. The graders are LLM-judged, so repeat runs
  vary.
  *Source: T2 `nexus_rdr/261-research-5`.*
- **✅ Verified** (source search) — In the nexus directory a reviewer's first
  turn is 78.3k to 83.3k tokens; the instructions blob is 54.6 to 55.1 KB
  (~/.claude/CLAUDE.md 21.9, AGENTS.md 25.5, MEMORY.md 5.9, rules 0.6); the
  skill listing is 30.4 KB; 1,235 subagent runs in 9.85 days.
  *Source: T2 `nexus_rdr/261-research-6`.*
- **✅ Verified** (spike, Phase 0 Step 1) — `omitClaudeMd` needs Claude Code
  2.1.271 or later, and an older client ignores the key and loads CLAUDE.md as
  today. The Claude Code changelog adds the key at line 5183, under the
  "## 2.1.271" heading. Client 2.1.270 ran two project agents, one with
  `omitClaudeMd: true`, with no error, and both had the project CLAUDE.md in
  context.
  *Source: T2 `nexus_rdr/261-research-7`; T2
  `nexus/rdr261-phase0-probe-2026-11-29`, Step 1.*
- **✅ Verified** (source search) — By a grader grep, one of the 25 eval cases
  dispatches an in-scope agent: a01-review-gate-dispatch. a01's graders read
  the parent's Agent call (the `subagent_type` and the Ship-when text), never
  the dispatched agent's hand-back, so no case can fail on a broken agent
  body. The grep is not a reading of the run data. Phase 0 Step 7 read the
  baseline's `report.json`: it carries no subagent types, and each run's
  trace is deleted after the run, so the report confirms a01's two dispatches
  and five zero-dispatch guards and cannot settle the other 19 cases. The
  list of cases that dispatch an in-scope agent comes instead from Phase 2
  Step 1's before-run with `--keep-temp`: the 25 cases plus the five new
  ones and the control, traces kept. Its traces confirm the grep: among the
  25 only a01 dispatches an in-scope agent.
  (T2 `nexus/rdr261-eval-before-run-2026-11-29`.)
  *Source: T2 `nexus_rdr/261-research-8`, `261-research-11`; T2
  `nexus/rdr261-phase0-probe-2026-11-29`, Step 7.*
- **✅ Verified** (source search) — Precedent: `line-editor` ships
  `omitClaudeMd: true` (nexus-qo7ie.1). The hook's byte budget test holds a
  plain seeded dispatch under 11,850 B for the conexus and sn strings
  together; the conexus string was last measured at 7,499 B, and the test
  drives a `general-purpose` dispatch only.
  *Source: T2 `nexus_rdr/261-research-9`.*
- **✅ Verified** (source search) — The frontmatter ships in the plugin, so it
  applies to every install. code-review-expert.md:112 tells the reviewer to
  check "Compliance with project-specific standards from CLAUDE.md files".
  After a plugin update the new agent files run against the old CLI for the
  rest of that session (version lockstep, RDR-143). With no CLI, the launcher
  serves a stand-in and the hook cannot inject (inferred, not read).
  *Source: T2 `nexus_rdr/261-research-10`.*
- **✅ Verified** (source search) — In an eval, a plugin MCP server runs only
  as a stand-in from `mocks/` (README lines 94-96); `mocks/nexus/` has
  stand-ins for `mailbox_send` and `nx_answer` only. `--mocks off` runs the
  real servers against the real store and the README forbids it on a machine
  with a live install (lines 83-84).
  *Source: T2 `nexus_rdr/261-research-11`.*
- **✅ Verified** (source search) — The gate-record instruction sits in the
  Post-flight bullet of exactly three agents (code-review-expert,
  substantive-critic, developer); the reviewers' copy also carries the
  `memory: user` bounding paragraph, and the critic's Completion Protocol
  says the gate record is mandatory. `tests/test_gate_record_tags_lint.py`
  pins all three. 28 test files read agent files; `test_plugin_structure.py`
  requires the Relay Reception and Context Protocol headings, "Agent-Specific
  PRODUCE", "RECOVER protocol" and a `CONTEXT_PROTOCOL.md` reference in every
  agent, and `test_relay_bead_field_wording.py` one reception line in all ten.
  *Source: T2 `nexus_rdr/261-research-12`.*
- **✅ Verified** (source search) — The rule surface a reviewer might apply:
  AGENTS.md's blocks, seven path-scoped `.claude/rules/` files, three
  `~/.claude/rules/` files, the sections of ~/.claude/CLAUDE.md, and the
  run-safety rules an agent that runs tests applies. Appendix B dispositions
  each one.
  *Source: T2 `nexus_rdr/261-research-13`, `261-research-18`.*
- **✅ Verified** (source search) — Each agent names its own Next Step target;
  the hook's storage docs are skipped for code-review and code-nav types;
  agent types appear plugin-qualified (`conexus:code-review-expert`, the hook
  payload) and bare (`code-review-expert`, a01's grader); the probe's omit
  variant removed 22,991 B for 8,410 tokens, about 2.7 bytes a token.
  *Source: T2 `nexus_rdr/261-research-14`.*
- **⚠️ Documented** (docs only) — Each hook's `additionalContext` string is
  capped at 10,000 characters, measured on its own even when several hooks
  run for the same event. Over the cap, Claude Code saves the text to a file
  and passes only the path and a 2,000-character preview, and it does not ask
  Claude to read the file; no setting raises the cap. When several hooks
  return `additionalContext` for one event, Claude receives every value. Not
  read: whether the SubagentStart section or `mcp_tool` hooks state anything
  different (the fetch was truncated). Phase 0 Step 2 tested it for a second
  SubagentStart `mcp_tool` hook: a 9,900-character string arrived whole, a
  10,500-character one was persisted to a file with a 2 KB preview, and the
  conexus string arrived whole beside each, so a combined 13.4k was not
  capped. The cap is per string and its threshold lies between 9,900 and
  10,500 characters; 10,000 is plausible but not pinned.
  *Source: code.claude.com/docs/en/hooks.md, "JSON output"; T2
  `nexus_rdr/261-research-17`; T2 `nexus/rdr261-phase0-probe-2026-11-29`,
  Step 2.*
- **✅ Verified** (source search) — Section sizes the body cuts must keep
  (bytes): code-review-expert's Test Falsifiability 3,903, two Verdict blocks
  2,301, Step 0 1,584, Rounds 1,259, Next Step 1,232, Completion Protocol 548,
  gate-record and memory text about 1,300; substantive-critic's Output Format
  through its three Verdict blocks 6,772, Core Competencies 2,545, Operating
  Principles 1,668, Critique Protocol 1,163; test-validator's FALSIFICATION
  4,247. Also AGENTS.md line 126 (remote pytest hand runs go through
  `scripts/watched_pytest.py`) and the lab-remote rules of
  ~/.claude/CLAUDE.md lines 125-133 (what counts as heavy, what stays local,
  background runs, exit 98).
  *Source: T2 `nexus_rdr/261-research-18`.*

### Critical Assumptions

- [x] In the nexus directory, `omitClaudeMd` on a project agent drops at least
  the user's ~/.claude/CLAUDE.md. — **Status**: Verified (Phase 0 Step 4:
  all four instruction files drop, outcome O1). It holds for a project agent
  through the linked-worktree runs, which loaded the agent from a project
  file; the primary-checkout runs passed it as `--agents` JSON and agree
  with them — **Method**: Spike
- [x] An older Claude Code (below 2.1.271) ignores the key without error. —
  **Status**: Verified (Phase 0 Step 1: client 2.1.270) — **Method**: Spike
  and changelog
- [x] A second SubagentStart `mcp_tool` registration delivers its own
  `additionalContext` string, measured on its own against the cap, beside the
  existing one. — **Status**: Verified (Phase 0 Step 2: the cap is per
  string, between 9,900 and 10,500 characters) — **Method**: Spike
- [x] An eval can put the hook's new text in front of a dispatched agent. The
  real hook cannot run in an eval (research 11), so the design records the
  hook's output in-process from each tree and serves it as a stand-in for the
  hook's tool. — **Status**: Verified for the stand-in and its scoping, false
  for project agents (Phase 0 Step 6): the runner serves a stand-in to an
  `mcp_tool` SubagentStart hook, and case-level mocks scope it per case; the
  eval sandbox does not load a project agent from a scaffold's
  `.claude/agents/` (three forced runs), so the local-copy check runs at
  Activation Step 3
  (Validation) — **Method**: Spike
- [x] An eval grader can read a dispatched agent's hand-back (the Agent tool
  result in the parent's transcript). — **Status**: Verified for an llm
  grader with `focus: trace` only (Phase 0 Step 6) — **Method**: Spike
- [x] The rules a reviewer applies fit in 8,000 characters. — **Status**:
  Verified for the draft in Appendix A; the shipped `.nexus/subagent-rules.md` is 7,865 characters — **Method**: Source Search

## Proposed Solution

### Approach

1. **The plugin's agent frontmatter is unchanged.** No `omitClaudeMd` in
   `conexus/agents/`. For other plugin users, every agent still loads their
   CLAUDE.md; the plugin is unchanged for them except for the body cuts and
   the protocol block (items 4 and 5), which are product changes for every
   user and are validated by the eval cases (Sam's ruling, research 19,
   item 1).
2. **nexus keeps generated copies of the five read-only agents** in its own
   `.claude/agents/`, named `nexus-code-review-expert`,
   `nexus-substantive-critic`, `nexus-deep-analyst`,
   `nexus-codebase-deep-analyzer` and `nexus-test-validator`, each with
   `omitClaudeMd: true`; the two reviewer copies also have the Skill tool
   disallowed (Sam's accept ruling 1). A script builds them from the plugin files; a test
   fails when a copy differs from what the script would build. The
   code-writing agents (developer, debugger, architect-planner,
   strategic-planner, deep-research-synthesizer) are not copied: they keep
   CLAUDE.md because they run the work it is written for.
3. **A project-named rules file, injected by a SubagentStart hook string of
   its own** into the agent types the project lists. nexus names
   `.nexus/subagent-rules.md` and the five local agent names in
   `.nexus/project.json`. The file copies the rules a reviewer applies from
   AGENTS.md, from ~/.claude/CLAUDE.md and from MEMORY.md (Phase 0 outcome
   O1: the rules file carries Appendix A sections A to D); each rule names
   its source. A project that sets nothing gets
   nothing injected.
4. **Agent bodies cut to their keep-list**, all ten plugin agents, by moving
   the protocol text that is truly shared into one block the hook injects
   and keeping the role text and the agent-specific protocol in each body.
   The size each body reaches is derived from what it must keep, per agent.
5. **The protocol block** (`_AGENT_PROTOCOL`) in the existing conexus
   SubagentStart string, for `conexus:` agent types, the local copies and a user-scope agent `nx agents
   install` composed from a conexus body.

   *Superseded at close (2026-12-02), items 4 and 5.* Item 4 as written moves
   all the shared protocol text out of the bodies. At close the start-of-work
   reads line was put back at the top of each of the ten bodies, because the
   hook channel alone lowered the agents' own tier reads (the close finding,
   Phase 2, "What the close found"; fix `18fc00eb8d` and `037eb0f503`,
   conexus 8.5.15). The protocol block is no longer the only home of that
   rule.

There is no CLAUDE.md fallback: a project without the setting has no agent
with `omitClaudeMd`, so it has nothing to restore.

### Technical Design

**The local copies.** `scripts/gen_local_agents.py` reads the five files
under `conexus/agents/` and writes `.claude/agents/nexus-<name>.md`. It makes
exactly these changes and copies every other byte:

- frontmatter `name:` becomes `nexus-<name>`;
- frontmatter gains `omitClaudeMd: true`;
- in the two reviewer copies only (`nexus-code-review-expert`,
  `nexus-substantive-critic`), `disallowedTools: [mcp__plugin_sn_serena]`
  (code-review-expert.md:8, substantive-critic.md:8) becomes
  `disallowedTools: [mcp__plugin_sn_serena, Skill]`, which drops the skill
  listing from their first turn (Sam's accept ruling 1). The three analyst
  copies keep Skill. Neither reviewer body calls the Skill tool: the skill
  names in code-review-expert.md:60, substantive-critic.md:61 and
  substantive-critic.md:274-276, 307 are context, not calls;
- frontmatter gains a YAML comment line naming the source file and its git
  blob id, and saying the file is generated and is not edited by hand;
- in the `description:` and body, a name of one of the five agents is
  renamed to `nexus-<name>` only where it matches a rename row of the table
  below; every other occurrence is copied as is. The table is the
  generator's, as literal patterns, so the rule is mechanical.

| Row | Pattern (`<n>` is one of the five names) | Action | Sites in today's uncut sources |
| --- | --- | --- | --- |
| R1 | `conexus:<n>` | rename | none today |
| R2 | `dispatch <n> alongside it` in `description:` | rename | code-review-expert.md:4, substantive-critic.md:4 |
| R3 | `` Dispatch `<n>` `` or `` dispatch `<n>` `` | rename | code-review-expert.md:273, 282 |
| R4 | `## Next Step: <n>` | rename | code-review-expert.md:292 |
| R5 | `Use <n> for` or `Use <n> to` | rename | codebase-deep-analyzer.md:13-15 |
| K1 | `agent="<n>"`, and "attributes this write to the <n> role" (bare) | keep | code-review-expert.md:76-77; substantive-critic.md:77-78; deep-analyst.md:77-78, 211, 223; codebase-deep-analyzer.md:77-78; test-validator.md:76-77 |
| K2 | `created_by="<n>"` | keep | deep-analyst.md:30, 257; codebase-deep-analyzer.md:30, 246, 247 |
| K3 | `"source_agent": "<n>"` | keep | deep-analyst.md:109; codebase-deep-analyzer.md:109 |
| K4 | `<n>` inside a `tags="..."` value | keep | deep-analyst.md:222, 249; codebase-deep-analyzer.md:215 |
| K5 | a Relationship line, `- **vs <n>**:` and the name in its text | keep | code-review-expert.md:358, 360; substantive-critic.md:243-244; deep-analyst.md:295-296; codebase-deep-analyzer.md:266, 268; test-validator.md:296 |
| K6 | the role named as a peer, not a target: "the same convention \`<n>\` uses" and "\`<n>\` emits" (backticked in the source), "<n> owns coverage analysis" and "<n> findings link to" (bare) | keep | code-review-expert.md:263, 310 (backticked), 288 (bare); deep-analyst.md:258 (bare) |

Line 2 of each source, `name:`, is the frontmatter rule above, not a table
row. With it, the table covers every occurrence of the five names in the
five sources at this tree (`grep -nE` for the five names over the five files
in `conexus/agents/`). Kept rows keep the plugin name on purpose: attributions keep T2
records, catalog links and the gate rollup slicing as before, and a
comparison names the role, not a copy to start. The rows' patterns, not
these line numbers, are what the generator applies; Phase 2 Step 4 writes
the fixed site list against the cut bodies, and an occurrence that matches
no row stops the generator with the file and line, so a body edit that adds
a name forces a row choice before the copies regenerate.

`memory: user` is copied as is, so each copy keeps agent memory under its own
name (`~/.claude/agent-memory/` keyed by the new name); the plugin agents'
memory is not carried over.

The script runs by hand (`uv run python scripts/gen_local_agents.py`) after
any change to one of the five source files, and with `--check` it writes
nothing and exits non-zero naming each copy that differs. The drift test,
`tests/test_local_agent_copies.py`, runs the generator in memory and fails
when any copy on disk differs from its output, when a copy is missing, when
`.claude/agents/` holds a `nexus-` file the generator would not write, or when
`subagent_rules_agents` in `.nexus/project.json` does not name exactly the five
generated agents. It is file-only and runs in the default loop, so a plugin
edit to one of the five source files fails develop until the copies are
regenerated. It fails CI rather than reporting. That is a narrowing of
RDR-258 rule (h) that Sam made for this test (T2
`nexus/sam-ruling-rdr261-scope-agentsmd-drift-2026-11-29`, item 3; research
19): it compares the agent text nexus's reviewers run, not a counted quantity,
and needs no re-baselining. Its owner is this RDR's epic, and the incident it
answers is a copy that silently falls behind the plugin agent it was built
from.

**How nexus dispatches the copies.** AGENTS.md (nexus's own file) gains one
hot-rule line: in this repository, dispatch the read-only roles as
`nexus-code-review-expert`, `nexus-substantive-critic`, `nexus-deep-analyst`,
`nexus-codebase-deep-analyzer` and `nexus-test-validator`, generated copies of
the conexus agents that start without CLAUDE.md and get the rules file
instead (RDR-261). Sam approved this line as part of the RDR (research 19,
item 2); it lands in Activation Step 2's commit. The plugin's orchestration
skill keeps choosing the role
(which reviewer, when, with which brief); the nexus line only says which copy
of that role to start, so it adds no routing rule against the plugin's
guidance precedence. The plugin text names no nexus agent (AGENTS.md hot rule
"process is product"). The hook's existing type regexes match the new names
as they match the old (`code-review` in `nexus-code-review-expert`,
`codebase-deep-analyzer` in `nexus-codebase-deep-analyzer`), so the copies
get the same storage-doc skips as the plugin agents.

**What else names the plugin agents.** The copies have their own names, so a
dispatch of `conexus:code-review-expert` never reaches one: the saving
applies only to dispatches that pick a `nexus-` name. Texts that name one of
the five plugin agents as a role to dispatch compete with the AGENTS.md line.
Found by `grep -rlE` for the five names over `conexus/`, `src/nexus/`,
`AGENTS.md`, `.claude/` and `docs/agents/` at this tree, leaving out code and
comments that name a type without dispatching it (`subagent_start.py:117`'s
regex, history comments in `src/nexus/hooks/__init__.py:466`,
`src/nexus/hooks/mailbox_drain.py:830` and its plugin copy,
`conexus/resources/agent-shared/MAINTENANCE.md:49`) and records of past runs
(`docs/agents/plugin-evals-history.md`):

- Plugin texts, which reach every user. Two hard-code the plugin type:
  `conexus/commands/review-code.md:23` (`subagent_type:
  conexus:code-review-expert`) and `conexus/commands/test-validate.md:23`
  (`subagent_type: conexus:test-validator`); a dispatch through either always
  starts the plugin agent. The rest name a role bare: the SessionStart
  guidance (`src/nexus/session_start_guidance.py:63-65`, "quality gate for
  code: `code-review-expert` AND `substantive-critic`"); the skills
  orchestration (`SKILL.md`, `reference.md`), rdr-gate-checklist,
  rdr-fix-checklist, rdr-research, rdr-close, rdr-accept-checklist,
  substantive-critique, deep-analysis, codebase-analysis,
  decision-drift-review, phase-review-gate and writing-nx-skills
  (`promotion.md:41`); the commands implement and analyze-code; the bodies
  of developer, strategic-planner, debugger and deep-research-synthesizer
  (their Next Step and Relationship text); and
  `conexus/resources/agent-shared/CONTEXT_PROTOCOL.md` and
  `RELAY_TEMPLATE.md` (relays per role); the fix-check text `nx rdr` prints,
  `src/nexus/commands/rdr.py:3140` ("Dispatch substantive-critic with ONLY
  that diff and the RDR file"); `conexus/registry.yaml`, whose agent entries
  carry `successors`, `predecessors` and `dispatches_to` lists naming the
  roles (for example :39, :157, :267) and which skills reference for
  metadata (`registry.yaml:1-5`); and `conexus/README.md`, the user-facing
  agent table and pipelines (:177-181, :252-260, :286). Left out as well:
  the "caught by" vocabulary of
  `conexus/resources/rdr_process/INCIDENT-TEMPLATE.md:46, 109, 146` and
  `AUDIT-PROMPT.md:135`, which records who caught a defect;
  `conexus/retrieval-agents.txt`, which no code reads
  (`retrieval-agents.txt:3`, "NOTHING READS THIS FILE"); and the eval
  graders that name the five (in a01, n04, o05 and o15 to o20), which
  check the plugin's own routing of the plugin
  names, and the plugin's suite names no nexus agent.
  The Activation commit edits none of these: the plugin's agents and texts
  stay as they are outside the body cuts (Sam's scope ruling, research 19,
  item 1), and plugin text names no nexus agent ("process is product").
- nexus texts, which the Activation commit edits. These three edits go
  beyond the one AGENTS.md line Sam approved (research 19, item 2); they are
  this RDR's proposal, not a Sam ruling, and the review of the Activation
  commit is where they are judged:
  `.claude/skills/site-page/SKILL.md:67-68` (`conexus:substantive-critic` and
  `conexus:code-review-expert` become `nexus-substantive-critic` and
  `nexus-code-review-expert`); `.claude/workflows/pressure-test.js:70` ("the
  two standing reviewers (code-review-expert, substantive-critic)" names the
  `nexus-` copies); and `docs/agents/hot-rules.md:17`, the long form of the
  review-gate rule, which gains the same pointer to the copies as AGENTS.md.
  `AGENTS.md:82`, the review-gate hot rule ("run both `code-review-expert`
  and `substantive-critic`"), is not reworded: Sam approved one AGENTS.md
  line, so the approved line goes directly after :82, where a reader of the
  review-gate rule meets the copy names next.

Activation Step 3 measures how many in-scope dispatches reach the copies and
holds that share to a bar.

**The settings.** Two new rows in `_audience.SETTINGS`, in both copies (the
plugin's `conexus/hooks/scripts/_audience.py` and the package's
`src/nexus/hooks/_audience.py`, which a test keeps identical):

- `Setting("subagent_rules", "line", None, True, False, "project only", None, 200)`:
  a path relative to the repository root;
- `Setting("subagent_rules_agents", "lines", [], True, False, "project only", [], 80)`:
  the agent types that get the file.

The reader refuses an absolute path, a path with `..`, and a path whose
resolved target is outside the repository, and reports each as a settings
problem, which `nx settings check` already prints. Project only: the rules
belong to the repository the agent works in. Neither key names an agent in
plugin code: the list lives in nexus's config.

**Which repository, and the departure from RDR-259.** The hook reads both
keys and the file from the checkout the payload's `cwd` sits in
(`_audience.project_root`, `_audience.py:326-331`), not from `_repo_root`
in `subagent_start.py`, which follows `--git-common-dir` to the main
checkout. A reviewer dispatched into a linked worktree reads the setting and
the rules file of the branch it reviews.

This departs from RDR-259's rule that the text and list keys come from the
session root's working-tree file (`_audience.py:15-17`; the session root is
the checkout at or above `CLAUDE_PROJECT_DIR`, :334-342, which stays at the
primary for a worktree subagent). RDR-259 chose the session root so the text
keys do not depend on a worktree's base (RDR-259 Decision 1), and lets the
payload checkout's copy add only strictness (the copy is read with
`_STRICTNESS_KEYS` only, `_audience.py:872`). For these two keys the
dependency on the base is the point: the rules a reviewer applies are the
ones of the branch under review, and reading the primary would review a
branch that changes the rules file against develop's copy. The departure
adds text and loosens nothing: the strictness keys combine as before, the
rules text is a read-only agent's guidance that nothing runs, and it reaches
the agent cleaned, capped and under a label that names the file and the
checkout. A file in the branch under review is the threat RDR-259 Decision 9
already puts outside its model for the other text keys.

**The reader change.** In both `_audience.py` copies (byte-identical today):

- `SETTINGS` (`_audience.py:103-119`) gains the two rows above.
- `_combine` copies the session root's text keys from a fixed tuple
  (`_audience.py:821`); the two keys join it, so `read_settings`, and through
  it `nx settings show` and `check`, report the session root's values and
  problems as for any key.
- `build_report` prints each text key's label from a second fixed tuple
  (`_audience.py:1300`); `subagent_rules` joins it, so `show` prints the
  label beside the path. `subagent_rules_agents` is never printed into a
  prompt and needs no label.
- A new reader, `subagent_rules_setting(payload) -> RulesSetting`, the
  helper the hook calls: it reads the working-tree `.nexus/project.json` of
  `project_root(payload)` through `_read_project_copy` (`_audience.py:789`)
  with only the two keys, runs the path checks against that checkout, and
  returns the path (or None), the agent list, the checkout, and the problems
  for the two keys. It never raises; on any error it returns no path, an
  empty list and the error as a problem.
- The path checks (absolute, `..`, resolved target outside the checkout)
  run in a helper both readers call, so the session-root reading behind
  `nx settings check` and the hook's reading refuse the same values. A
  refused value is dropped to absent, as `_validate` drops any bad text
  (`_audience.py:529-540`), and its reason is a `Problem` with key
  `subagent_rules`. The hook takes the "refused and why" line from that
  problem through `format_problem` (`_audience.py:169-172`), so the reason
  reaches the agent although the value does not.
- `provenance_label` raises `KeyError` for any pair it does not know
  (`_audience.py:175-201`), so it gains the pair
  `("subagent_rules", "project")` with this text: "This project's
  `.nexus/project.json`, in the checkout at `<checkout>`, names `<path>` as
  the rules for this agent. Its text follows." The checkout is the one the
  file was read from, so a reader can tell a worktree's file from the
  primary's.
- `_validate` words a bad item of any `lines` key as "a question"
  (`_audience.py:525`), right only for `brief_questions`. The word becomes
  per key: "a question" for `brief_questions`, "an agent name" for
  `subagent_rules_agents`.

**The hook-tool declarations.** Besides the audience entries below, the new
tool is declared in the two places every hook tool is: a `HookToolSpec` for
`subagent_rules` in `HOOK_TOOLS` (`src/nexus/mcp/hooks.py:228`), which
registers it on the server, and `mcp__plugin_conexus_nexus__hook_subagent_rules`
in `_ALLOWED_HOOK_TOOLS` (`src/nexus/hooks/auto_approve.py:142-147`), which
lists hook tools by name; `test_every_registered_conexus_tool_is_auto_approved`
fails on a registered hook tool missing from that list
(`auto_approve.py:28-31`).

**The injection, in a string of its own.** A second SubagentStart
registration in `conexus/hooks/hooks.json`, an `mcp_tool` hook calling a new
tool `hook_subagent_rules` on the conexus server, returns only the rules
section. It is separate from the existing hook because the cap is per string
(research 17): the existing conexus string is about 7.5 KB at its seeded
worst case (research 9), and the rules file (Appendix A drafted it at about 6.9 KB; as
shipped it is 7,865 characters) beside it would pass 10,000 characters. On its own string, the rules section has the
full cap.

```text
// Illustrative; verify helper names against _audience during implementation
def hook_subagent_rules(payload) -> HookResult:
    rs = subagent_rules_setting(payload)      # payload checkout, the two keys only
    if _bare(payload["agent_type"]) not in rs.agents:
        return nothing
    refused = [p for p in rs.problems if p.key == "subagent_rules"]
    if refused:
        return additional_context("SubagentStart", format_problem(refused[0]))
    if rs.path is None:
        return nothing
    return additional_context("SubagentStart", rules_section(rs.checkout, rs.path))
```

`_bare` strips a leading plugin prefix (`conexus:`) and compares exactly, so
a substring of another type's name does not match. Only `conexus:` is
stripped, and a listed entry is read the same way (`conexus:nexus-test-validator`
in the list matches the type `nexus-test-validator`), so the list and the
payload meet on the bare name; `show` and `check` report the entry as
written. The section is the file's
text after its provenance label (the reader change above gives the label's
text), cleaned first. `_audience.py` cleans file-controlled text before it
prints it, but its cleaner cannot take a multi-line file: `clean_text`
(`_audience.py:146-151`) drops every character in `_UNSAFE_CATEGORIES`
(Cc, Cf, Zl, Zp, :122), and the newline and tab are Cc, and it cuts to a
byte limit. So a second cleaner sits beside it, `clean_file_text(text)`,
which drops every character in those four categories except `\n` and `\t`:
bidi marks and zero-width characters (Cf) go, `\r` goes (a CRLF file
arrives with LF endings), the line and paragraph separators U+2028 and
U+2029 go, and it cuts nothing. The file is read as UTF-8 (a decode error is
"unreadable"), cleaned, and the 8,000-character cap is checked on the
cleaned text, which is what the agent receives. The cap and its margin: the file is
injected only when it is at most 8,000 characters, which leaves 1,900
characters under 9,900, the low end of the measured threshold (Phase 0 Step
2), for the label and the notice lines; Appendix A drafted the file at about 6.9 KB, and as
shipped (`.nexus/subagent-rules.md`) it is 7,865 characters, so it has 135
characters of room under the file cap and about 2,000 under 9,900.

The 8,000-character cap is necessary but not sufficient, because the unit of
the per-string cap is unknown (Phase 0 Step 2 bracketed it with ASCII text).
The hook also holds its emitted JSON to 9,900 characters, and it writes that
JSON escaped, as pure ASCII, so the one length is the same in characters,
UTF-8 bytes and UTF-16 units. A file under 8,000 characters can still pass
it: 7,000 quote characters are 14,000 characters escaped, and 4,000 two-byte
characters are 24,000. Such a file gets the size line, not a truncation the
agent would not know about. The file is opened once, without following a
link in its last component and without blocking on a FIFO, and the open
descriptor is checked to be a regular file before anything is read. The
settings reader has already resolved the path, every link in it followed, to a
real path inside the checkout, and the open takes that real path. So a file
swapped for a link after that check is refused, and one swapped for a FIFO or
a directory is not read. A directory in the middle of the path swapped for a
link after the check is not covered: that needs a local writer racing the
hook, which RDR-259 Decision 9 puts outside its model. The file is read up to
64 KiB, the settings file's own limit.

What each case injects, once, here and nowhere else:

- agent type not listed, or no list: nothing;
- listed, key unset: nothing (the project turned on the list but not the
  file; `nx settings check` reports it);
- listed, value refused (absolute, `..`, outside the repository): one line
  saying the value was refused and why, taken from the reader's problem for
  the key (the value itself is dropped);
- listed, file missing or unreadable: one line naming the path and the
  reason;
- listed, file over 64 KiB, or not a regular file (a directory, a FIFO, a
  link swapped in after the check): one line naming the path and the reason;
- listed, file empty after cleaning (nothing, or only whitespace and the
  characters the cleaner drops): one line saying so, and no label;
- listed, cleaned file over 8,000 characters, or whose emitted JSON would
  pass 9,900 characters: one line giving its size (and, for the second, the
  emitted length); the file is not injected;
- listed, file present and within both bounds: the label and the file.

**The protocol block.** A new constant, `_AGENT_PROTOCOL`, about 1.5 KB, in
the existing conexus string for `conexus:` agent types, for any type the
project lists in `subagent_rules_agents` and for a user-scope agent `nx agents
install` composed from a conexus body (`_composed_from_conexus`, found by the
marker line that command writes; Phase 2 Step 2). It carries only text that is the same
in every body today: read the T1, T2 and T3 tiers before work, validate the
relay's required fields and, when one is missing, run the recovery steps the
body names (search T3, T2 and T1, then `bd list --status=in_progress` only where the
project has a `.beads/` directory, then flag the gap), write findings back
before returning, and skip the nexus tool steps when the tools are absent. It
does not carry the Next Step instruction: each agent's target and condition
differ (research 14), so each body keeps its own. It replaces `_RELAY` for
those types, whose relay table it contains; every other block, including the
storage docs that `_classify` skips for code-review and code-nav types, is
sent exactly as today. Counted in characters, the unit of the cap:
`_RELAY` is 429 characters (`subagent_start.py:165-176`, measured with
`len()` on this tree), and the block is about 1,500 as designed, so the
string grows by about 1,071 net; built, `_AGENT_PROTOCOL` was 1,502
characters at first build, a net of 1,073 over `_RELAY`. Measured with `len()` on the tree of conexus 8.5.13,
`_AGENT_PROTOCOL` is 1,580 characters and `_AGENT_PROTOCOL_BEADS` (the variant for a project with a `.beads/` directory)
is 1,621, a net of 1,151 and 1,192 over `_RELAY`. The Phase 2 review restored two
clauses the cut bodies had carried (the pre-flight reads are mandatory even when
the answer feels available, and structural inapplicability is the only valid
skip), and the auto-link recipe (`_NX_AUTOLINK`, sent to the types that get the
storage docs) gained the link-context JSON shape `catalog/auto_linker.py` reads:
the block was then 1,665 characters, a net of 1,236 over `_RELAY`, and the recipe
557. The 1,665 is the block as of that review round; the 1,580 above is smaller for two
later changes: `4808d74e11` (nexus-y1ijm.2) moved the `bd` recovery step out of the
default block into `_AGENT_PROTOCOL_BEADS` (1,665 to 1,584 for a project without
`.beads/`, 1,625 with), and `a9b3f97afe` reworded the write-back sentence (1,580 and
1,621). The figures below that derive from 1,665 are as of the review round, and the
current ones follow them. The largest case that carries the block is not `general-purpose`,
which keeps `_RELAY`, nor a code-review type, which skips the storage docs
(`_classify`, `subagent_start.py:534-547`, applied at :665-675). It is
`conexus:developer`, which gets the storage docs and, as an implementer type
(`_IMPLEMENTER_TYPE_RE`, :129, applied at :677-678), the brief check: 7,423
characters seeded today and 7,758 with every settings key at its cap (round 3
critique's measure). Among the listed types the largest that no type regex
skips is `nexus-substantive-critic`, which gets the storage docs but not the
brief check. With the net added, `conexus:developer` at caps was 8,831
characters decoded (9,136 after the review round). In the cap's own unit, the
emitted string (see "The emission form"), it was 9,040 characters and 9,352
UTF-8 bytes, and after the review round 9,359 characters and 9,671 UTF-8 bytes, 229
bytes under 9,900, the low end of the threshold Phase 0 Step 2 measured. Measured
again on `5c123cfd0d`, with the block at 1,580 and the other rows as they now are:
`conexus:developer` at caps is 9,378 characters and 9,690 UTF-8 bytes, 210 bytes
under 9,900, and 9,040 and 9,076 at the seeded worst case. With a `.beads/`
directory (the 1,621 variant) at caps it is 9,419 characters and 9,731 bytes, 169
under, the tightest case. A test holds every one of these cases under 9,900 in
characters and in bytes (Test Plan).

**The emission form.** The cap test's unit is the emitted JSON, and
`json.dumps` writes every non-ASCII character as a six-character escape
(twelve beyond the BMP). The caps fixture of RDR-259's byte budget pads each
text with two-byte characters, so in the escaped form `conexus:developer` at
caps is 10,510 characters, past the 10,500 that Phase 0 saw become a file
path and a preview, and `general-purpose` is 9,431 (both measured on the
Phase 1 block); decoded they were 8,831 and 7,758, and are 9,136 and 7,900 now. The conexus string (`subagent_start`) therefore emits non-ASCII as itself
(`additional_context_utf8` in `_io.py`; the decoded text is unchanged), with
the escaped form as the fallback for text that cannot be encoded as UTF-8, a
lone surrogate from a file name. Measured at caps in that form after the
Phase 2 review round (block 1,665, as of then): `conexus:developer` 9,359 characters and 9,671 UTF-8
bytes, `general-purpose` 8,117, `nexus-substantive-critic` 8,084, a code-review
type 5,071; at the seeded worst case 9,021, 7,779, 8,030 and 5,017 (Phase 1:
9,040 and 9,352 bytes, 7,961, 7,765, 4,908; 8,702, 7,623, 7,711, 4,854). On
`5c123cfd0d` (block 1,580), at caps: 9,378 characters and 9,690 bytes, 8,221 and
8,533, 8,103 and 8,210, 5,090 and 5,197; seeded: 9,040 and 9,076, 7,883 and 7,919,
8,049 and 8,085, 5,036 and 5,072 (characters and bytes, in the order above). A
composed `worktree-developer` measures as `conexus:developer` and has its own
cap cases. All are under 9,900 in characters and in bytes. The rules hook is the exception and stays
escaped, for the reason in the cap paragraph above: its text is a project's
file, so its length in the other units must be bounded too. A test driver
that reads these hooks through a pipe reads UTF-8 explicitly, since the pipe
otherwise takes the locale's code page and the escaped form hid that.

The shared text goes into the hook, not into a file each agent reads,
because the hook's text is always in the first turn and a file is read only
when the agent chooses to read it. The audit is the evidence on choosing: 30
of 40 conexus skills had no call in 19 days.

*Superseded at close (2026-12-02).* The comparison above is between a hook
and a file the agent must choose to read. It left out a third place, the
agent body, and the close found that the place matters. The body sits in the
system prompt; the hook's text arrives as a late attachment. After the body
cut moved the pre-flight reads into the hook's block, the reads fell
(`nexus-deep-analyst`'s diagnosis, bead nexus-y1ijm.4 comment, 2026-12-02
10:22, recorded in the close finding, Phase 2). The later position as the
cause is that diagnosis's reading, not an isolated test; the three-dispatch
check after the fix shows the body line works, not a rate. "Always in the
first turn" did not make the hook's text equal to the body's in effect.

**The bodies.** Each plugin body keeps:

- its frontmatter, its role (what it checks, how it reasons), its Ship-when
  rounds text and its mandatory output blocks (code-review-expert's Test
  Falsifiability and Verdict; substantive-critic's Critique Summary and
  Verdict; test-validator's FALSIFICATION and report);
- its own Next Step target and condition;
- in code-review-expert, substantive-critic and developer, the gate-record
  paragraph and, in the two reviewers with `memory: user`, the paragraph that
  keeps agent memory from standing in for the T2 gate record; in
  substantive-critic, the Completion Protocol line that the gate record is
  mandatory and its checklist line. These stay in the bodies, not the
  protocol block, because they belong to three of the ten agents and the
  bounding paragraph is safe only beside the `memory: user` line in the same
  file. `tests/test_gate_record_tags_lint.py` stays as it is and stays green;
- a short Relay Reception section (the five-item checklist and the recovery
  pointer) and a short Context Protocol section (its `CONTEXT_PROTOCOL.md`
  reference and the Agent-Specific PRODUCE list), which
  `test_plugin_structure.py` and `test_relay_bead_field_wording.py` require.

The rest of the shared-heading text goes. There is no single byte cap: the
keep-list sets each body's size (research 18). Estimated from the section
census, before any wording cut: code-review-expert about 15 KB (its mandated
templates and kept paragraphs alone pass 11 KB); substantive-critic about
15 KB once its three Verdict blocks merge into one; test-validator about
11 KB; deep-analyst about 9 KB; codebase-deep-analyzer about 8.5 KB. Phase 2
Step 3 writes the keep-list for each of the ten agents before cutting, and a
body's exit is that it holds its keep-list and nothing else from the shared
headings; its measured size is recorded, and no size is a pass or fail line.
Cuts inside mandated templates merge repeated blocks and drop prose that
restates what the template already enforces; they do not drop a check or a
template field.

**Audience declarations.** `tests/plugin-audience.yaml` gains the new
registration (`hook_subagent_rules`, audience `SETTING:subagent_rules_agents`),
the two settings in the header list, an `EVERY-USER` entry for
`_AGENT_PROTOCOL`, and the predicate lists of both modules. `docs/settings.md`
gains the rows, printed by `uv run python -m tests._settings_doc`.

**What the trim saves.** Measured values are in Research Findings; the
expectation is in Validation, Performance Expectations.

### Existing Infrastructure Audit

| Proposed Component | Existing Module | Decision |
| --- | --- | --- |
| `subagent_rules`, `subagent_rules_agents` | `_audience.py` `SETTINGS`, plugin and package copies | Extend both: two rows, the two text-key tuples, a payload-checkout reader, a label pair and the per-key problem word (Technical Design, the reader change) |
| Rules injection | `conexus/hooks/hooks.json`, `src/nexus/hooks/`, `src/nexus/mcp/hooks.py` `HOOK_TOOLS`, `auto_approve._ALLOWED_HOOK_TOOLS` | New registration and tool, declared in both tool lists; its own string |
| Protocol block | `_RELAY` in `subagent_start.py` | Replace for `conexus:` types, listed types and a user agent `nx agents install` composed from a conexus body; unchanged for others |
| Local agent copies | none | New generator and drift test; plugin agents unchanged |
| Long-form protocol | `conexus/resources/agent-shared/` | Reuse as the reference the block names |
| Gate-record and memory text | the three writer bodies | Keep in place; its lint unchanged |
| Audience entries | `tests/plugin-audience.yaml` | Extend |
| Hook stand-in for evals | `conexus/evals/mocks/` | Extend, as Phase 0 Step 6 finds possible |

### Decision Rationale

`omitClaudeMd` is the only switch that removes CLAUDE.md from a subagent; the
hook can add text but cannot remove any (research 4), and it cannot carry a
whole CLAUDE.md back (research 17). Putting the key on nexus's own copies
keeps the change inside nexus, where the rules file exists, and leaves every
other user's agents as they are. Generating the copies keeps one source of
the agent text; the drift test keeps the copies honest. A rules file named by
the project keeps nexus's rules out of plugin text, as RDR-259 requires, and
any project can do the same with its own copies. Putting the shared protocol
in the hook replaces up to ten copies with one and uses a channel that is
already in every first turn.

*Superseded at close (2026-12-02).* The last sentence no longer describes
the design. The hook channel alone lowered self-initiated tier reads (the
close finding, Phase 2), so each of the ten bodies again opens with a
start-of-work reads line, repeated on purpose (8.5.15). The rest of the
paragraph still holds.

## Alternatives Considered

### Alternative 1: Trim only the hook and the bodies, keep CLAUDE.md

**Description**: Cut the bodies and the hook; leave instruction files alone.

**Pros**: No rules file, no copies, nothing depends on a client version.

**Cons**: The hook is about 5% of the first turn (research 6). The instruction
files are the largest block a subagent receives, and this leaves them in place.

**Reason for rejection**: It leaves Gap 1 open. Sam ruled for `omitClaudeMd`
(item 7).

### Alternative 2: `omitClaudeMd` in the plugin with a CLAUDE.md fallback through the hook

**Description**: The plugin's five agents get the key; for a project with no
rules file, the hook injects the project's and the user's CLAUDE.md.

**Pros**: One set of agent files; nexus dispatches the plugin names.

**Cons**: A hook string is capped at 10,000 characters and a longer one
reaches the agent as a path and a preview (research 17); nexus's two files
(AGENTS.md and ~/.claude/CLAUDE.md) are 47.7 KB, so other users' reviewers would get a preview of their rules.

**Reason for rejection**: Unworkable under the cap; Sam's ruling replaced it
(research 17).

### Alternative 3: Shared protocol in one file each agent reads

**Description**: Bodies say "read `agent-shared/PROTOCOL.md` first".

**Pros**: Plugin-only change; no PyPI release; the text ships with the bodies.

**Cons**: It costs each agent a tool call, and an agent that skips the read
works without the protocol. The audit shows on-demand guidance mostly goes
unread.

**Reason for rejection**: It is less reliable than the hook, and nothing
enforces the read. If Phase 1 is delayed, it is the fallback (Failure Modes).

### Briefly Rejected

- **Hand-maintained copies**: two copies of five bodies drift; the generator
  and the drift test exist to stop that.
- **The rules file inside the existing conexus string**: 7.5 KB plus the
  file (about 6.9 KB drafted, 7.9 KB shipped) passes the cap.
- **`omitClaudeMd` on the code-writing agents too**: outside Sam's ruling
  (item 7 names the five), and those agents use most of CLAUDE.md.
- **A user-level rules key**: a second merge rule in RDR-259's table; a later
  RDR can add it.

## Trade-offs

### Consequences

- Positive: each read-only dispatch in nexus through a local copy loses about
  55 KB of instruction text (outcome O1: about 55,550 characters, all four
  files of the attachment) and part of the repeated protocol. Phase 0
  measured the omit half alone at 75,813 to 56,533 first-turn tokens in the
  nexus directory.
- Positive: the shared protocol has one home, so a protocol change is one
  edit.
  *Superseded at close (2026-12-02).* It has several homes now: the
  start-of-work line in each of the ten bodies, the hook's protocol block and
  its T1 lines, and `CONTEXT_PROTOCOL.md`. A change to the tier-read rule is
  an edit in each of them. The repetition is the cost of the fix for the
  lowered reads (the close finding, Phase 2).
- For other plugin users: their agents keep CLAUDE.md. What changes for them
  is the body cuts and the protocol block, with the saving those bring and
  one cost: in the version-skew window (a plugin that updated while the nx
  CLI did not) their agents run the cut bodies without the block for a
  session (Risks and Mitigations, third risk).
- Negative: nexus carries five generated files and a generator, and its
  sessions must dispatch the `nexus-` names to get the saving; a session that
  dispatches the plugin name gets today's behaviour, and the plugin commands
  `/conexus:review-code` and `/conexus:test-validate` always do, since they
  hard-code the plugin type (Technical Design, "What else names the plugin
  agents"). Activation Step 3's adoption bar measures how much of the saving
  lands.
- Negative: the two reviewer copies cannot load a skill (accept ruling 1);
  regenerating without the disallow reverses it.
- Negative: Sam's personal rules now exist in two places, his file and the
  rules file. The copy names each source, so a stale rule can be traced, but
  nothing keeps the copy current.

### Risks and Mitigations

- **Risk**: a local agent stops applying a rule it applied before, because
  the rule was in CLAUDE.md and not in the rules file.
  **Mitigation**: Appendix B dispositions every rule of AGENTS.md,
  `.claude/rules/`, `~/.claude/rules/` and ~/.claude/CLAUDE.md, and Appendix A
  carries the ones a reviewer applies. The seeded SQLite check (Validation,
  run at Activation Step 3) needs a rule only the rules file supplies. The
  rollback is one nexus commit.
- **Risk**: the local copies are dispatched before an installed hook carries
  the rules file, and they run with neither CLAUDE.md nor rules.
  **Mitigation**: the copies, the AGENTS.md line and the two settings land in
  one nexus commit after the release with the hook is installed (Activation
  Step 2).
- **Risk**: the first session after a plugin update runs against the old CLI
  (RDR-143), or the CLI is missing. In nexus the rules hook then injects
  nothing. For every plugin user, the cut bodies run against the old hook,
  which sends `_RELAY` and no `_AGENT_PROTOCOL` (`subagent_start.py:661`): the
  tier reads before work, the write-back before returning and the
  skip-when-absent step that moved into the block are missing from that
  session's dispatches, and the code-review and code-nav types, which also
  skip the storage docs (:665-675), get no tier read order or write-back rule
  at all.
  **Mitigation**: the cut bodies ship in the same conexus release as the hook
  (accept ruling 4). With no plugin-only fast-lane cut while the body-cut
  commits are on develop and unreleased (Activation Step 1), no release
  carries cut bodies without the block, so the window is only a plugin that
  updated while the nx CLI did not. The SessionStart lockstep hook bounds that
  window: it compares the plugin's version with the CLI's
  (`conexus/hooks/scripts/version_lockstep_hook.py:10-24`) and, on a
  mismatch, starts the CLI upgrade in the background, so the window ends at
  the next session. Its notice goes to the main session's model only, as
  `additionalContext` (`_wrap_context`, :417-429): "The conexus CLI (nx) may
  be out of lockstep with plugin v<version>. An extras-preserving upgrade has
  been dispatched in the background; it takes effect on your next session.
  No action needed now." (`build_context`, :432-441). The user sees no
  message, and the notice says nothing about subagents. What the user can
  notice is that session's subagents skipping the tier reads and the
  write-back unless the brief asks for them; each body's Relay Reception
  checklist is kept (Technical Design, the bodies). With no CLI, the lockstep
  hook does nothing (:793-798) and `nx_setup_notice.py` gives the session's
  one missing-CLI message; such a user has no conexus MCP server, so the steps
  the block carries name tools the agent does not have. The design still
  relies on the lockstep hook, not on a one-line pointer to the protocol
  block in each cut body: what the hook does is end the window, by starting
  the upgrade at the first session that has it, so the cost is one session
  per skew, while a pointer would add text to every first turn of all ten
  agents, for every user, for good, to cover that one session.
  *Superseded at close (2026-12-02).* Two claims in this risk were
  falsified. The exposure was not limited to skew sessions: with the hook
  and the bodies in lockstep, the hook channel alone still lowered the
  agents' own tier reads (the close finding, Phase 2, "What the close
  found"). And the rejection of a per-body line did not stand: 8.5.15
  (`18fc00eb8d`, `037eb0f503`) put a start-of-work reads line at the top of
  each of the ten bodies. It is not a pointer to the block; it names the
  three reads and the one valid skip itself. The cost this paragraph weighed
  (added text in the first turn of all ten agents, for every user) was
  accepted. That the line also narrows the skew window, because a body that
  carries it does not depend on the hook for the reads, is inferred, not
  measured.
- **Risk**: a Claude Code client older than 2.1.271 rejects the unknown key
  on a project agent.
  **Mitigation**: Phase 0 Step 1 checks this before any code. Only nexus
  sessions see the copies.
- **Risk**: body cuts change a plugin agent's output in a way the 25-case
  suite cannot see, because no case grades a dispatched agent's hand-back
  (research 8).
  **Mitigation**: the agent-outcome cases, run before and after (Validation),
  and the transcript reading in Activation Step 3.
- **Risk**: other instruction files the harness loads for nexus (AutoMem,
  path-scoped `.claude/rules/`, `~/.claude/rules/`, a nested
  `tests/CLAUDE.md`, a `CLAUDE.local.md`) also stop under `omitClaudeMd`.
  **Mitigation**: Phase 0 Step 5 recorded each (outcome O1): AutoMem and
  `~/.claude/rules/` drop, and the rules file carries section C for MEMORY.md
  and section B's pointer for `~/.claude/rules/ci-cost-discipline.md`, while
  `~/.claude/rules/context7.md` reaches the agent through the sn plugin's
  SubagentStart text (Appendix B). The path-scoped `.claude/rules/` file and
  the nested `tests/CLAUDE.md` still load, and no `CLAUDE.local.md` exists, so
  Appendix B gains nothing. Other users are not affected.

### Failure Modes

- Visible cases, each a line in the transcript and a problem in
  `nx settings check`: a refused value, a missing or unreadable file, a file
  over the 8,000-character cap, a list with no file key (the injection table
  above).
- Silent cases, where the rules hook adds nothing and the agent does not
  know: the CLI is not installed or cannot start (the launcher's stand-in,
  research 10); the hook times out or raises; the first session after a
  plugin update while the old CLI is still running (RDR-143); the
  `_audience` import fails and the readers return nothing; a local copy
  dispatched into a worktree whose branch predates the Activation commit,
  whose checkout has neither the keys nor the file (they land in one commit),
  so the payload checkout lists no agent and the hook injects nothing. In
  each, a local copy runs with neither CLAUDE.md nor the rules. Only nexus
  sessions that dispatch a local copy are exposed to that.
- Silent for every plugin user, in the version-skew window: a plugin that
  updated while the nx CLI did not runs the cut bodies against the old hook,
  which sends `_RELAY` and no `_AGENT_PROTOCOL`, so that session's subagents
  lack the tier reads and write-back the block carries (third risk under
  Risks and Mitigations). Neither the user nor the subagents are told. The
  SessionStart lockstep hook gives the main session's model an
  `additionalContext` notice that an upgrade is running and that no action is
  needed, and starts that upgrade, which takes effect the next session.
- A plugin that updated while the running nexus MCP server did not: the
  second `SubagentStart` entry names `hook_subagent_rules`, which that server
  lacks. Probed on Claude Code 2.1.332 (T2
  `nexus/rdr261-l6-missing-hook-tool-2026-11-29`): the hook errors with
  `Unknown tool: hook_subagent_rules` as one ERROR line in the debug log, the
  subagent starts, and the other hooks' context arrives whole. Nothing reaches
  the subagent or the user, so a listed type runs without CLAUDE.md and
  without its rules until the server restarts on the new version, the same
  skew as the protocol block's.
- `omitClaudeMd` ignored (old client): the local copy loads CLAUDE.md and the
  rules file, as today plus the file.
- The drift test red after a plugin edit: develop is red until the copies are
  regenerated, which is the intended signal. The body cuts land before the
  copies exist: Activation Step 2 builds the copies from the cut bodies.
  After that, any commit that changes one of the five source agents (a later
  edit, or a revert of the body cuts under Day 2 Operations) regenerates the
  copies in the same commit.

## Implementation Plan

### Prerequisites

- [x] Sam accepts this RDR; the epic and one child bead per phase are created
  at accept (ruling item 5).
- [x] Phase 0 is done and its outcome is recorded (T2 `nexus/rdr261-phase0-probe-2026-11-29`).
- [x] The before-run of the 30 eval cases and the control exists, with kept
  traces (Phase 2 Step 1; T2 `nexus/rdr261-eval-before-run-2026-11-29`);
  research 5's baseline stays the earlier reference.

### Minimum Viable Validation

Two things, both in scope. First, the eval after-run meets the pass bar in
Validation (accept ruling 2) on 30 scored cases: the 25 and the five plugin
agent-outcome cases (the control o20 is run and recorded, not judged). Second, after the combined release (accept ruling 4),
Activation Step 3 reads three local-copy transcripts dispatched from the
nexus directory (the CLAUDE.md attachment gone, the rules file present after
its label in its own hook string, a first turn below 72k tokens), runs
the seeded local-copy check as a scripted transcript read, and records the
adoption share against its bar (the bar's numbers, 80% over at least five
dispatches, confirmed by Sam on 2026-11-30). That check is the
sixth case of accept ruling 3; Phase 0 Step 6 found the eval sandbox cannot
load a project agent (three forced runs), so under that ruling it runs at
activation, not in the eval. It is not dropped; dropping it is Sam's call.

### Phase 0: Probe from the nexus directory (no repo edit)

#### Phase 0 outcome (2026-11-29)

Outcome **O1** (T2 `nexus/rdr261-phase0-probe-2026-11-29`; Claude Code
2.1.332, the conexus code-review-expert body, one read-only dispatch per
variant on `tests/test_gate_advisory.py`). In the linked worktree the agent
was a project agent file in its `.claude/agents/`; in the primary checkout,
where no file was placed, it was passed as `--agents` JSON. First-turn
tokens:

| Working directory | (a) no key | (b) `omitClaudeMd` | (d) `omitClaudeMd`, Skill disallowed |
| --- | --- | --- | --- |
| nexus primary checkout | 75,813 | 56,533 | not run |
| linked worktree | 71,040 | 51,603 | 38,915 |

Under `omitClaudeMd` all four files of the instructions attachment drop, in
both directories: ~/.claude/CLAUDE.md (21,878 characters),
~/.claude/rules/context7.md (576), the project CLAUDE.md, which is AGENTS.md
(25,784), and the AutoMem MEMORY.md (6,048). The nested `tests/CLAUDE.md` and
the path-scoped `.claude/rules/external-service-limits.md` still load in every
variant, so Appendix B gains no lines. No `CLAUDE.local.md` exists in either
checkout. The rules file therefore carries Appendix A sections A to D. Step 1
verified the 2.1.271 floor (research 7). Step 2 found the cap per string,
with its threshold between 9,900 and 10,500 characters, so the design stands
(Step 2's result). Step 6 found a stand-in reaches a dispatched agent and
scopes per case, an `llm` grader with `focus: trace` reads a hand-back, and
the eval sandbox loads no project agent (three forced runs), so the seeded
local-copy check runs at Activation Step 3 (Step 6's result). Step 7 found the baseline report
cannot list the dispatching cases, so Phase 2 Step 1's kept-trace before-run
does (Step 7's result). The `agent_type` a project agent's
SubagentStart payload carries was observed in Phase 1 Step 0 (Claude Code
2.1.332, T2 `nexus/rdr261-project-agent-type-payload-2026-11-29`): it is the
agent's bare frontmatter name (`nexus-code-review-expert` for the copy of that name), with no plugin
prefix and no project marker, and the Phase 1 tests pin that.

#### Step 1: Verify the version floor

Read the Claude Code changelog for the release that added `omitClaudeMd` and
for how an older client treats an unknown agent frontmatter key; where an
older client is at hand, dispatch one agent carrying the key. If the floor is
2.1.271 and older clients ignore the key, the plan stands. If it is false:

- an older client that ignores the key but whose floor is higher changes only
  the number this RDR states;
- an older client that refuses to load an agent with the key loses only the
  local copies, and only in nexus sessions on that client: Activation Step 2
  waits until every nexus host runs a client at or above the floor (the
  laptop runs 2.1.332). Phases 1 and 2 go ahead.

#### Step 2: Verify the cap on SubagentStart `mcp_tool` hooks

Register, in a scratch copy of the plugin, a second SubagentStart `mcp_tool`
hook whose tool returns 9,900 characters, and another returning 10,500, and
dispatch one subagent per case. Record what arrives: the whole text, or a path
and a preview, and whether the existing conexus string still arrives beside
it. If the cap holds per string, the design stands. If two strings are
combined against one cap, the rules section moves to the conexus string for
the listed types and the conexus string drops the blocks those types do not
use (the storage docs are already skipped for review types) until the total
is under 9,900 characters, measured by the Test Plan's cap test.

Result (Phase 0 outcome): the cap is per string, with the threshold between
9,900 and 10,500 characters. At 10,500 the text was persisted to a file with
a 2 KB preview; the conexus string arrived whole beside the second string,
and a combined 13.4k was not capped. The design stands, and the cap test's
line is 9,900.

#### Step 3: Build the variants

Copy `conexus/` to a scratchpad as before. Build a local copy of
code-review-expert with the generator's changes by hand, in a scratch
`.claude/agents/` of a nexus linked worktree: variant (a) without the key,
(b) with `omitClaudeMd: true` (the shape of the three analyst copies), (d)
with `omitClaudeMd` and Skill disallowed (the shape of the two reviewer
copies, Sam's accept ruling 1).

#### Step 4: Dispatch from the nexus directory

From that worktree, run one read-only dispatch per variant (the probe's
`claude -p` command, with the worktree as the working directory) on a file
under `tests/`, so a nested `tests/CLAUDE.md` load and a path-scoped
`.claude/rules/` file can show up. Repeat (a) and (b) once from the primary
checkout's path, read-only, because the auto memory path is keyed to the
directory. Record the `agent_type` the SubagentStart payload carries for a
project agent.

#### Step 5: Record what arrives

For each run, record from the subagent transcript: which instruction files
arrive (user CLAUDE.md, AGENTS.md, AutoMem, `.claude/rules/*`,
`~/.claude/rules/*`, nested `tests/CLAUDE.md` after a read, `CLAUDE.local.md`
if present), the skill listing, and the first-turn tokens.

#### Step 6: Prove the eval path

On one dry case: a stand-in for a hook's tool (the probe used a tool of its
own; the agent-outcome cases stand in `hook_subagent_start`) reaches a
dispatched agent through the SubagentStart `mcp_tool` hook; a stand-in can be scoped to
some cases (case-level mocks, or a second suite root with its own `mocks/`);
an eval sandbox loads a project agent from the scaffold's `.claude/agents/`;
and a grader can read the dispatched agent's hand-back. If a stand-in cannot
reach the agent, the agent-outcome cases carry the protocol block and the
rules text in their fixture. If the sandbox cannot load a project agent, the
seeded local-copy check falls back to a scripted transcript read at
activation (Activation Step 3), per Sam's accept ruling 3; dropping it is
Sam's call, not a step's.

Result (T2 `nexus/rdr261-phase0-probe-2026-11-29`, Step 6, one dry case
each): (i) a stand-in called from a SubagentStart `mcp_tool` hook reached
the dispatched subagent, whose transcript carries the stand-in's text as a
hook context element; (ii) case-level mocks scope a stand-in per case (a case
without the mock got "no mock" and no text), and a suite-root mock works too;
(iii) the sandbox did not load a scaffold's project agent, in three forced
runs (a case whose prompt forces the dispatch, three of three runs, after a
first unforced attempt): each Agent call returned "Agent type 'probe-agent'
not found", with only the plugin and built-in agents listed, so the seeded
local-copy check runs at Activation Step 3; (iv) an `llm` grader with `focus: trace` reads the hand-back (the
trace carries the Agent tool result), while a `regex` grader cannot: a
target of `source: trace`, `source: final`, `source: transcript` or the
string `final` was refused at case load, and only `source: file` loads.

#### Step 7: Read the baseline run data

Read the baseline's `report.json` and list the cases that dispatched an
in-scope agent, to replace research 8's grader grep.

Result (Phase 0 outcome): the report cannot replace the grep. It carries no
subagent types, its per-run trace paths point into directories deleted after
each run, and only `tool_used` graders record a count. It shows a01's
code-review-expert and substantive-critic dispatches and zero dispatches in
five guard cases (n01, n04, n05, o04, o05); it cannot say whether any of the
other 19 cases dispatch deep-analyst, codebase-deep-analyzer or another
in-scope agent. The list therefore comes from a new before-run with
`--keep-temp`: Phase 2 Step 1's before-run is that run, the 25 cases plus the
five new ones and the control with kept traces, and its traces are read for
every `subagent_type`. Read (T2 `nexus/rdr261-eval-before-run-2026-11-29`,
all 93 runs): among the 25 only a01 dispatches an in-scope agent
(`conexus:code-review-expert` and `conexus:substantive-critic`, once each,
3 of 3 runs), and the other 24 make no Agent call of any type, so the 25
never reach deep-analyst or codebase-deep-analyzer; o15 to o20 each dispatch
their own agent, 3 of 3.

Phase 0 is done when a table per variant is in T2 and one outcome below is
chosen; it was, and the outcome is O1 (Phase 0 outcome above). The outcomes,
and what each would do to the plan:

- **O1. All instruction files drop** (user CLAUDE.md, AGENTS.md, AutoMem):
  the rules file carries Appendix A sections A to D. Expected saving is the
  full 54-55 KB.
- **O2. CLAUDE.md files drop, AutoMem stays**: section C goes from the rules
  file (MEMORY.md still arrives); the saving is about 48 KB.
- **O3. Only the user's CLAUDE.md drops; AGENTS.md stays**: section A and the
  AGENTS.md lines of section D go from the rules file; the saving is about
  22 KB.
- **O4. Nothing drops in the nexus directory**: `omitClaudeMd` delivers
  nothing here. Phases 1 and 2 keep the protocol block and the body cuts; the
  local copies, the rules hook and the settings are dropped, and this RDR goes
  back to draft for that half.
- **Nested and path-scoped files**: if a nested `tests/CLAUDE.md` or a
  path-scoped rule stops loading under `omitClaudeMd`, the rules file gains
  the lines Appendix B marks for that case. Both still load (Phase 0
  outcome), so it gains none.

### Phase 1: Code Implementation, hook and settings

Tests first, in the three RDR-259 fixtures (plain, project-strict,
user-strict). This phase touches the package (`src/nexus/hooks/`), the
plugin's `hooks.json` and the plugin's copy of `_audience.py`, so it ships in
a conexus release that carries both.

#### Step 1: The settings

`subagent_rules` and `subagent_rules_agents` rows in both `_audience.py`
copies; path checks and problem reporting; the reader change of Technical
Design (the two `_combine` and `build_report` tuples, the
`subagent_rules_setting` reader of the payload checkout, the refused-reason
problem, the `provenance_label` pair and the per-key word for a bad `lines`
item).

#### Step 2: The rules hook

The `hook_subagent_rules` tool and its registration, the bare-name match, the
checkout resolution, `clean_file_text` and the injection table.

#### Step 3: The protocol block

`_AGENT_PROTOCOL` for `conexus:` and listed types, replacing `_RELAY` for
those types only (Phase 2 Step 2 added the composed user-scope agents).

#### Step 4: Declarations

Audience entries, the `HOOK_TOOLS` and `_ALLOWED_HOOK_TOOLS` entries, the
`docs/settings.md` rows and a changelog fragment.

Review: code-review-expert and substantive-critic, then test-validator.
Native Windows before the push (AGENTS.md rule 14; `src/nexus/hooks/**` and
`conexus/hooks/**` are in the Windows set). Done when the Phase 1 tests are
green on macOS and Windows.

This phase ships in the combined release with Phase 2's body cuts and RDR-260
Phase 1 (Activation Step 1, accept ruling 4). It would be safe alone: with no
project listing an agent, the rules hook injects nothing, and the protocol
block replaces text the agents already get.

### Phase 2: Code Implementation, agent bodies, copies and frontmatter

#### Step 1: Agent-outcome cases and their before-run

Done on the branch (T2 `nexus/rdr261-eval-before-run-2026-11-29`). The five
plugin agent-outcome cases are `conexus/evals/o15-agent-code-review-expert`
to `o19-agent-codebase-deep-analyzer` (Validation's case table), and the
control is its own case directory, `o20-agent-code-review-expert-empty-standin`,
with its own empty mock. Each grader of a hand-back is an `llm` grader with
`focus: trace`, since a `regex` grader cannot target the trace (Phase 0
Step 6 (iv)); the dispatch itself is a `tool_used` grader. Each of o15 to
o19 carries a case-level mock of the SubagentStart hook's tool,
`<case>/mocks/nexus/hook_subagent_start.md`, recorded per case and per agent
type by `scripts/record_subagent_start_standin.py`, which calls the tree's
`nexus.hooks.subagent_start.run` in-process from an empty non-git directory
with an empty home and a fixed agent id (so the T2, T1, knowledge-map and
linked-RDR sections are empty) and has a `--check` mode that exits 1 on
drift. The rules hook, `hook_subagent_rules`, is not stood in: it injects
nothing for a `conexus:` type, and no case's fixture writes a
`.nexus/project.json`. The sixth case of accept ruling 3, the seeded
local-copy check, is not an eval case: the sandbox cannot load a project
agent (Phase 0 Step 6 (iii)), so it is the scripted transcript read of
Activation Step 3. It is not dropped; dropping it is Sam's call.

Outside the cases, this step edited two files. `tests/test_eval_corpus_lint.py:54-55`
asserts exactly 31 prompt files and 101 grader files (the 25 cases, the five,
and the control). `conexus/evals/README.md` gained the cases in its case
table, says in its letter list how an agent-outcome case is graded, corrects
the claim that a `regex` grader reads "the trace or a log" (only `source:
file` loads, Phase 0 Step 6 (iv)), and adds case-level mocks
(`<case>/mocks/`) to its layout.

The before-run: 31 case directories, three runs each on the uncut bodies,
with the command of Validation, Testing Strategy, including `--keep-temp`.
It is merged: the first run for the 27 cases whose graders did not change,
and reruns of o15, o16, o17 and o20 on the same uncut bodies after two
rounds of grader fixes (a grader had asked for a heading the test-validator
body never emits, and two checked a block's position instead of its
presence). Totals: all 31 cases 0.9812; the 25 at 0.9767 with 23 at 3 of 3
(research 5's baseline: 0.968, 21); the five agent-outcome cases 5 of 5 at
3 of 3; the control 3 of 3. Below 3 of 3 among the 25: rdr-synthesis-ranking
1 of 3 and asks-echo-before-send 2 of 3, the counts the after-run is judged
against under pass bar condition 4. Its kept traces give Phase 0 Step 7's
dispatch list (Step 7's result). Noise caveat: on the uncut body, o17's
test-validator gave no FALSIFIED or NOT FALSIFIED verdict in one of three
runs of the second grader round, so pass bar condition 1 (3 of 3 after) may
fail on noise for that one grader; a failure there is rerun under condition
4, and changing the bar is Sam's call.

#### Step 2: Census of the tests that read agent files

Done (nexus-y1ijm.3). Research 12's command, widened (`grep -rlE 'conexus/agents|agents/\*\.md|agent_files\(|["'"'"']agents["'"'"']'`
over `tests/`, leaving out the ten recorded CLI evidence files under `tests/cc-validation/`, which are not readers; with them it
finds 48 at this RDR's tree and 49 now), finds 38 files at the RDR's tree (39 after this change adds the protocol test), not 28: the extras are mostly the word "agents" meaning the CLI verb or `docs/agents/`, and e2e libraries that
count or walk the plugin tree. The 24 files that can read an agent body were run on the cut bodies together
(833 tests): 828 passed and 5 failed on the first run. Two of the five were the ledger tests (undeclared drift), cleared by declaring
the ten files; the other three are in the table. After the three edits and the ledger entries all 24 files are green.

| Test file | What it reads | Do the cuts break it? | Disposition |
| --- | --- | --- | --- |
| `test_gate_record_tags_lint.py` | the gate-record sentence in the three writers, the five memory clauses in the two reviewers, the critic's two completion lines, no plugin file composing gate tags | No: the sentence, the clauses and both lines are kept verbatim | Unchanged, green |
| `test_relay_bead_field_wording.py` | the reception line in all ten | No: the short Relay Reception keeps the five-item checklist | Unchanged, green |
| `test_plugin_structure.py` | required sections and frontmatter fields; the planner's Review Gates; **the RECOVER block: step 6 "Proceed with available context" and a scratch-search step** | The RECOVER test, yes: it pinned six numbered steps the bodies no longer carry (the hook's `_AGENT_PROTOCOL` sends them); `_extract_recover_block` also read to the next heading, so its pins read whatever prose followed | The RECOVER test now pins what a body keeps (the pointer to the RECOVER protocol in CONTEXT_PROTOCOL.md, T3, T2 and T1 named in order, "documenting assumptions") and a new case pins that `_AGENT_PROTOCOL` carries the steps; the stale-`nx memory get` check stays; `_extract_recover_block` now ends at the first blank line, the relay paragraph, so the pins read only that; the other pins unchanged, green |
| `test_agent_conditional_wording_lint.py` | `bd` lines under the `.beads/` conditional; the "not available in this session" clause in all ten; the HARD-GATE blocks (at least five, each with the clause); the developer's stacked-review sentence | No: the Beads sections, the clause (in the short Relay Reception), the five HARD-GATEs and the developer's sentence are kept | Unchanged, green |
| `test_review_agent_verdict_vocabulary_lint.py` | the Verdict mandate and one field set in both reviewers | No: both Verdict blocks are kept; the critic's two examples are now one | Unchanged, green |
| `test_plan_audit_guidance_lint.py` | `round_number`, `budget_rounds`, the verdict strings, "evaluate the loop" in strategic-planner; its ledger case | The ledger case only, until the files were declared | Unchanged, green after the ledger entries |
| `test_agents_cmd.py` | the composed worktree-developer agent: **`## Pre-flight` and `## Post-flight` in `developer.md`** and in the composed body | Yes: both headings are removed with their sections | The two headings leave the list and the activation check anchors on `## Core Principles`, the method's first section; see the finding after the table |
| `test_user_wording_lexicon.py` | internal ids and people named in agent text; a floor of 3,000 lines scanned | The floor, yes: the ten bodies now read 2,463 lines | Floor lowered to 2,000 (a non-vacuity floor on the cut corpus; the scan itself is unchanged) |
| `test_session_start_guidance.py`, `test_t2_retention_and_signature_guidance.py`, `test_doc_skill_decay_lint.py`, `test_plugin_markdown_paths_lint.py` | agent text for stale names, retired forms and broken links; or an agent file's existence | No | Unchanged, green |
| `test_sn_plugin.py` | each agent's `disallowedTools` frontmatter against the sn hook's denial sets; no body names Serena | No: frontmatter untouched | Unchanged, green |
| `test_plugin_release_drift_ledger.py` | every changed file under the plugin surface is declared | Yes, as designed: ten changed files | Ten entries in `conexus/PENDING_RELEASE.md`, one path each, saying they ship only with the client release that carries the hook block |
| `tests/scripts/test_context_budgets.py`, `test_context_budgets_report_mode.py`, `tests/fixtures/context-budgets.txt` | a byte baseline per agent file; synthetic trees | The ceilings file only: ten files shrank | The ten entries lowered to today's sizes (only those ten; the other files that moved since the last review are not this change's); the unit tests use synthetic trees, green |
| `test_conexus_readme_counts.py`, `test_plugin_install.py`, `test_plugin_ledger.py`, `tests/scripts/test_push_check_gate.py` | the number of agent files, their names, or a synthetic path | No | Unchanged, green |
| e2e libraries `plugin_canary.py`, `plugin_out_of_repo.py`, `stub_claude.py`; `compact_outcome_scenario.py`, `compact-outcome-gate.sh` | the plugin tree for out-of-repo path references and descriptions; a synthetic plugin; `docs/agents/*.md` | No: not in the default loop, none reads body sections | Unchanged |
| `test_engine_release_skill_parity.py`, `test_worktree_skills_identity_work.py`, `prose_edit/test_brief.py`, `test_cli_registration.py`, `test_upgrade_cmd.py`, `test_procedure_mvv.py`, `test_procedure_transcripts.py`, `test_red_run_fix_signal.py`, `lua_runtime/test_verbs_transcripts.py`, `scripts/test_claude_workflows.py`, `e2e/plugin_out_of_repo_gate_test.sh`, `e2e/scenarios/00_debug_load.sh` | `docs/agents/`, the prose-edit plugin, or "agents" as a CLI verb or a trace field | No: not conexus agent files | Unchanged |

Finding from the `test_agents_cmd.py` row, and its fix. `nx agents install worktree-developer` composes
`~/.claude/agents/worktree-developer.md` from `developer.md`, and that agent type is not `conexus:`-prefixed and is not in a project's
list, so the hook sent it `_RELAY`, not `_AGENT_PROTOCOL`. With Pre-flight and Post-flight cut from `developer.md`, the composed agent
would have lost the tier reads, the recovery steps and the write-back instruction. The hook now gives the protocol block to any agent
type whose `~/.claude/agents/<type>.md` carries the marker line `nx agents install` writes after the frontmatter and names conexus as an
input (`subagent_start._composed_from_conexus`); it reads the marker, not a name, so it names no agent. `test_agents_cmd.py` composes the
real file and checks the hook recognises it, so a marker reworded on one side fails; `tests/hooks/test_subagent_start_protocol.py` holds
the table (a composed agent gets the protocol, an unrelated user agent, a marker without conexus, a quoted marker mid-line and a
non-file-name type get `_RELAY`) and the cap cases for a composed developer. The composed agent keeps the `${CLAUDE_PLUGIN_ROOT}` links,
which `agents_cmd.py` rewrites to the installed path, so they resolve.

#### Step 3: Cut the bodies

Done (nexus-y1ijm.3). Each body was cut by keeping the sections its keep-list names, copied verbatim, and replacing the shared
Relay Reception and Context Protocol text with short sections; nothing inside a kept section was reworded except the three cuts inside
mandated text listed below. A scratch script (not committed) took the kept sections from the uncut file by heading anchor, so the keep-list
was its spec; the uncut bodies are at `2abc595f6a` and the diff is the record.

Kept in all ten: the frontmatter; Usage Examples; the role text; the short Relay Reception (the five-item checklist with the exact
reception line, "If validation fails" pointing at the RECOVER protocol in `CONTEXT_PROTOCOL.md` and naming T3, T2, T1, then the skip
clause for absent nexus tools); Beads Integration; the body's own Next Step block and condition; the short Context Protocol (the
`CONTEXT_PROTOCOL.md` reference and the Agent-Specific PRODUCE bullets). A heading-anchored cut takes the text under a cut heading with it, so the first build lost two pieces of role text that sat under
the Relationship and Project Context headings; the review round found them by comparing every line of the uncut bodies with the
cut ones, and no other body lost one. Cut from all ten: Conexus Tool Reference with Retrieval
preference, Pre-flight, Post-flight, the standard Project Context sentence, the "Store using these naming conventions" trailer, and
Relationship to Other Agents. Usage Examples (0.4 to 0.7 KB a body, 5.1 KB in all) and Beads Integration (0.3 to 0.8 KB a body, 5.1 KB
in all) are not on the Technical Design's keep list; they were kept because both are agent-specific and neither is in the hook block.
They are the next candidates if the after-run shows room.

| Body | Bytes before | Bytes after | Also kept | Also cut |
| --- | ---: | ---: | --- | --- |
| `architect-planner.md` | 19,908 | 12,021 | Architectural Pattern Discovery and its process section; the `nx_plan_audit` contract bullet of Relationship; Output Format; HARD-GATE | Link Context (the hook's AUTO-LINK RECIPE sends it), Persistence (the HARD-GATE restates it) |
| `code-review-expert.md` | 24,794 | 18,727 | new "Gate record and attribution" section: the gate-record sentence and the bounding memory paragraph, verbatim, with `agent="code-review-expert"`; Step 0; Test Falsifiability; Recommended Next Step and its block; Rounds; both Verdict blocks; Completion Protocol | none beyond the common cuts |
| `codebase-deep-analyzer.md` | 19,241 | 11,934 | Link Context (the hook skips the storage docs, AUTO-LINK RECIPE included, for a code-navigation type); one `agent="codebase-deep-analyzer"` line for the same reason; Phase 0 and the analysis method; RDR Awareness; Quality Assurance and Deliverables; HARD-GATE | Persistence (the HARD-GATE restates it) |
| `debugger.md` | 18,823 | 10,606 | Sibling Context; Prior Debug Traces Search; the debugging method; the Communication Protocol bullets and the closing paragraph (they sat under the Relationship heading, so the first build lost them; restored in the review round); HARD-GATE | Link Context, Persistence |
| `deep-analyst.md` | 21,439 | 12,581 | the analytical process with Prior Evidence Check; Completion Protocol (sequence and checklist); Explanation Structure; Intellectual Rigor; Integration Points; HARD-GATE | Link Context, Persistence, the "If Verification Fails" steps of Completion Protocol (one line replaces them) |
| `deep-research-synthesizer.md` | 23,800 | 16,687 | Link Context (its `cites` link type is its own); PDF Processing; Core Capabilities; Persistence in one paragraph (T3 default; T2 or T1 when the relay names a target, as `rdr-audit` does); the research phases; Workflow Position; Quality Metrics; Stop Criteria; Edge Cases; HARD-GATE | the Persistence call blocks |
| `developer.md` | 26,293 | 19,002 | "Gate record and attribution": the gate-record sentence and the fix-round sentence, verbatim, with `agent="developer"`; Prior Implementation Search; Core Principles; Technical Standards; Completion Hand-Back; Tool Usage less its two storage paragraphs; Problem-Solving; Quality Standards; Circuit Breaker; ESCALATION; Escalation Triggers; Foreground Verification; Completion Protocol; Workflow Position; Execution Philosophy | the "Nexus Knowledge Store" and "Nexus Memory (T2)" paragraphs of Tool Usage |
| `strategic-planner.md` | 24,603 | 17,872 | item 6 of the reception checklist (the RDR status check); Planning Process with the audit rules; Bead Content Requirements; Persistence in one paragraph (no HARD-GATE restates it here); Completion Protocol (sequence and checklist); the `nx_plan_audit` bullet of Relationship; Critical Reminders, Beads Commands Reference, Output Format, Quality Gates | the "If Verification Fails" steps (one line replaces them), the Persistence call block |
| `substantive-critic.md` | 27,026 | 19,863 | "Gate record and attribution" as in the reviewer; Core Competencies; Critique Protocol; Completion Protocol with "the gate record is mandatory" and "- [ ] T2 gate record written"; Output Format; Verdict with its mapping rule, `ship_blockers` text and fallback rule; Operating Principles; Nexus Knowledge Usage; Scope Awareness | one of the two Verdict examples (the clean-RDR one; the not-justified one stays), the "If Verification Fails" steps |
| `test-validator.md` | 18,614 | 12,443 | the one-line role statement (it sat under the Project Context heading, so the first build lost it; restored in the review round); every role section (coverage, quality, FALSIFICATION with its shapes and setup checks, failure analysis), Validation Workflow, Output Format, Build System, Quality Gates | none beyond the common cuts |
| Ten bodies | 224,541 | 151,736 | | |

The three cuts inside mandated text: the critic's two Verdict examples became one (the mapping rule and the field set carry the
other), and the "If Verification Fails" steps in three Completion Protocols became one line. No template field and no check was
dropped. Against the Technical Design's estimates (code-review-expert about 15 KB, substantive-critic about 15 KB, test-validator about
11 KB, deep-analyst about 9 KB, codebase-deep-analyzer about 8.5 KB) the cut bodies are larger by 1.4 to 4.9 KB each (debugger, not estimated, is 10.6 KB); the estimates
were made before the keep-list. The gap is the sections kept that the Technical Design's list does not name (Usage Examples, Beads,
the Completion Protocols, Link Context in codebase-deep-analyzer, the Persistence paragraphs). No size is a pass or fail line.

Plugin-surface bookkeeping done with the cuts: the ten files are declared in `conexus/PENDING_RELEASE.md` (the combined release carries
them with the hook block, Activation Step 1), and their entries in `tests/fixtures/context-budgets.txt` are lowered. The check's total is now 739,854 bytes against the 850,000
alarm line, 2,183 over its baseline of 737,671 (verdict report, not a failure): the asks skill grew 236 bytes with the review round's
skill edit, and the rest is files other changes grew (`pdf-process.md` +1,567, the orchestration skill +191 and reference +22, the
upgrade skill +160, `continuation.md` +27, the mailbox skill -20), none of the ten agent bodies.

#### Step 4: The generator, the copies and the drift test

Done (nexus-y1ijm.3), on the branch `feature/nexus-y1ijm.3-rdr261-local-copies`, cut from the cuts' merge commit `f986d2aee6` and not
for develop until Activation Step 2; the cuts of Step 3 are on `feature/nexus-y1ijm.3-rdr261-phase2`, which carries only what goes to
develop. The drift test landed red first (a collection error: the generator did not exist), then the generator and the copies turned
it green.

`scripts/gen_local_agents.py` implements the rename table as `_classify` (R1 to R5, K1 to K6, one literal pattern each), refuses an
occurrence that matches no row with `<file>:<line>` and writes nothing, `--check` writes nothing and exits 1 naming each differing,
missing or stray copy, and the frontmatter comment line carries the source's git blob id (computed from the file's LF bytes, so it
matches `git hash-object` on any checkout). `.claude/agents/nexus-{code-review-expert,substantive-critic,deep-analyst,codebase-deep-analyzer,test-validator}.md`
are its output. `tests/test_local_agent_copies.py` (51 tests) holds the fixed site list re-censused on the cut bodies: 20 occurrences,
8 renamed (R2 x2, R3 x2, R4 x1, R5 x3) and 12 kept (K1 x3, K2 x3, K3 x1, K4 x1, K6 x4). Against the table above: the Relationship
cut removed every K5 site, so K5 has no site today and keeps its row, and the Post-flight cut removed the K1 sites of the analysts and
the validator (test-validator has no occurrence left but its own `name:`). The test has an oracle written in the test (the design's
frontmatter rules and `SITES`, not the generator), and it goes red naming the file after a one-character source edit, a hand edit to a
copy, a deleted copy, a stray `nexus-` file and a rules-agent list that names four, five plus one, a duplicate, bare names, a string or
nothing; it fails when it finds fewer than five copies.

`.nexus/project.json` is not touched on that branch. A first version set `subagent_rules_agents` there so the drift test could pin
it, and a settings test went red: the reader reports a list with no `subagent_rules` file as a problem ("lists agent types but
subagent_rules names no file"), so the two keys and the rules file are one Activation Step 2 unit. The drift test therefore checks the
list only once it is set (exactly the five, and its rules file present), and requires `subagent_rules` to be absent while the list is
absent.

Three findings from this step; the first two are prerequisites of Activation Step 2 (below, numbered the same way). First, the sn
plugin's SubagentStart hook injects its Serena and Context7 sections to any agent type outside two fixed sets of `conexus:` names
(`sn/hooks/scripts/subagent_start.py:72-82`), so a `nexus-` copy, which denies Serena in its frontmatter, still gets the 2.7 KB Serena
section (and the 0.75 KB Context7 section for `nexus-test-validator` and `nexus-codebase-deep-analyzer`, which deny Context7 too),
telling it to use tools it cannot call. The fix is not to add the five names to those sets: the sn plugin is installed by every user,
and a nexus name does not belong in it. It has to be generic: derive the denial from the dispatched agent's own `disallowedTools`, or
read it from a project setting. `test_sn_plugin.py`'s pin (the sets equal the plugin agents' denials) then follows the derivation: it
pins that the derived denials equal the plugin agents' frontmatter. Second, `code-review-expert.md` (the role paragraph) tells the
reviewer to check "compliance with project-specific standards from CLAUDE.md files", and a copy starts without CLAUDE.md, so on a
copy that line points at a file the agent does not have; the rules file carries the project's standards there. The generator copies
every other byte, so the line stays; the author decided that in the activation commit (linda, 2026-12-01, nexus-y1ijm.4), and it can be reversed by editing the plugin body (it is plugin text, which names no nexus file). The rules file's opening also covers `nexus-test-validator`'s "test command from CLAUDE.md" line. Third, the copies
keep the plugin's `${CLAUDE_PLUGIN_ROOT}/resources/agent-shared/` links, which nothing substitutes in a project agent; they are
references the hook's text already carries, and the design copies every other byte.

#### Step 5: The after-run

Run the same 31 case directories (30 scored cases and the control o20) with
the same command and `--keep-temp`, on the cut plugin bodies. First
re-record o15 to o19's `hook_subagent_start` mocks from the branch tree with
`scripts/record_subagent_start_standin.py`, so the five carry the branch
hook's output (with `_AGENT_PROTOCOL`); o20 keeps its empty mock, and the 25
carry none, as in the before-run. The rules hook is not stood in (Phase 2
Step 1; Validation, stand-ins). Compare run for run with the before-run
against the pass bar (accept ruling 2). The seeded local-copy check is not
part of this run; it runs at Activation Step 3 (accept ruling 3).

Review: both reviewers on the cuts, with the eval results in the brief.
Done when the pass bar is met.

Done (nexus-y1ijm.3), 2026-11-30; evidence T2 `nexus/rdr261-eval-after-run-2026-11-30` and
`nexus/rdr261-asks-echo-diagnosis-2026-11-30`. The after-run ran the 31 case directories on the cut bodies (conexus tree of
`0366dc2d6d`, graders as in the before-run, five mocks re-recorded, `--check` exit 0), three runs each, 93 in all. Overall score 0.9839
(before 0.9812), pass rate 0.9677 (90 of 93, as before), 29 cases passed. The pass bar's four conditions:

| Condition | Result |
| --- | --- |
| The mandatory-block graders (Verdict, FALSIFICATION verdicts, Critique Summary) | Every run 3 of 3 on o15 to o19 and on the control o20: met |
| `a01-review-gate-dispatch` | 3 of 3: met |
| The 25 cases at or above 0.93 | 0.980 (0.9767 before): met |
| Fewer passes after than before triggers a six-run rerun that must pass at least 2x(before)-1 | `asks-echo-before-send`, 2 of 3 before and 1 of 3 after; the rerun of three more runs gave 0 of 3, so 1 of 6 against a bar of 3 of 6: **not met** |

`rdr-synthesis-ranking` went the other way (1 of 3 before, 2 of 3 after). No agent-outcome case fell.

The condition 4 miss, and what it was. Sam ruled the cuts hold until `asks-echo-before-send` was diagnosed and back to 3 of 6 or better
on today's tree (T2 `nexus/sam-ruling-rdr261-condition4-hold-2026-11-30`). The diagnosis did not find the cuts to be the cause, and
this RDR does not say they are not: an uncut-body A/B on the same tree gave 2 of 6 (against the cut bodies' 1 of 6), and a rerun of
the before tree gave 3 of 6; pooled, the before tree passes 5 of 9 and the after tree 3 of 12, a difference of about p 0.2 at this
n, which does not separate a cause from noise. What the runs did show is that the case fails on both trees in the same two ways: the
model treats "then send both" in a change reply as the confirmation and sends the retention answer without a second echo-back, or it
splits the reply and sends the unchanged ask. The skill text ("A 'change' reply sends nothing") was read per ask. A second defect
was in the grader: `change-is-echoed-again-and-nothing-is-sent` required the recorded words to be "quoted verbatim from the user's
message", and the skill also allows the chosen option's own text, so a correct run that recorded option text failed.

The two edits. The asks skill now says a reply that changes any answer sends nothing, not even the unchanged asks, even when it also
says to send (`conexus/skills/asks/SKILL.md`, ec9d679d0b; its checkbox says "also when it says send"; it is declared in the plugin
ledger): 4 of 6 on today's tree with no sends in any run, and both failures were the grader defect. The grader now accepts a
verbatim span or the chosen option's text (b0b819b37f; Sam approved the change, T2 `nexus/sam-ruling-rdr261-asks-echo-grader-2026-11-30`):
with both edits 6 of 6, no sends. The 4 of 6 and 6 of 6 runs used a scratch copy of the `conexus/` tree of `0366dc2d6d` (the cut bodies
as first built) plus the two edits, not the shipping tip. The fix works on that tree; the cuts are not shown to cause the drop.

The shipping tip, and the hold. Two results on the `conexus/` tree of `b5de5e595d` (the asks skill and the `o06` grader equal the
branch's), recorded in T2 `nexus/rdr261-asks-echo-diagnosis-2026-11-30` and `nexus/rdr261-asks-echo-turn-by-turn-2026-11-30`.
(1) The single-turn eval: 5 of 6, with no unconfirmed send in any run. It did not test the mid-conversation change, because the model
answered all three scripted messages in one turn and folded the change into its first echo-back. (2) Sam ruled that the hold is not
lifted by that run and needs a turn-by-turn test first (T2 `nexus/sam-ruling-rdr261-hold-needs-turn-by-turn-2026-11-30`).
`claude plugin eval` takes one prompt per case, so the turn-by-turn run used a driver: the three messages fed one at a time to
`claude -p --input-format stream-json`, each sent after the previous result, on the same tree, with hooks and MCP off and the case's
`nx` stub refusing anything but `nx ask`. Result 6 of 6: at turn 2 an echo-back of both asks with the words recorded and no send, and at
turn 3 a re-echo of both asks with retention at 30 days, a confirmation request and no send; no run called `nx ask` to answer in any
turn. About 1.83 USD. The hold is therefore met. This is a scripted driver outside the eval's own harness; it is evidence for the
skill's behaviour on this tree, not a change to the eval's pass bar.

Evidence limits. The graders read the mandatory blocks of five of the ten bodies (code-review-expert, substantive-critic,
test-validator, deep-analyst, codebase-deep-analyzer), so architect-planner, debugger, developer, strategic-planner and
deep-research-synthesizer have no outcome eval. In all 18 agent runs on both arms Nexus was unreachable in the sandbox (every hand-back
says T1 was not written), so no run observed the tier reads, the write-back, a gate-record write or the link-context seeding, the very
text the cuts moved to the hook. Activation Step 3's transcript reads are where those are observed. The after tree also carries
develop's 8.5.11 backmerge (hooks, logging), which the asks case does not touch; the mocks were recorded before the review round
restored the protocol clauses and the JSON shape, and re-recorded after it. The after-run cases were not rerun after the review round's
text restorations (debugger's Communication Protocol, test-validator's role line, the pre-flight clause and the JSON shape in the hook),
so the shipping text is one the eval has not scored except through the asks rerun above.

What the close found (2026-12-02; nexus-y1ijm.4). Activation Step 3's record said nothing about the tier reads, and the close
critique (`nexus_rdr/261-close-critique-2026-12-02`, S1) raised that. The counts are the author's follow-up count, recorded in that
critique record. A discovery read is a search or list (`search`, `memory_search`, `query`, `answer_plan_search`, `scratch` search or list), as
against a directed read, a get by title or id (`memory_get`, `scratch` get, `store_get`); "any read" counts both. The share of dispatches with any tier read fell from the plugin names before activation to the
`nexus-*` copies since: substantive-critic 137 of 165 (83%) to 4 of 9, code-review-expert 73 of 129 (57%) to 4 of 12. A diagnosis by `nexus-deep-analyst` (bead nexus-y1ijm.4 comment, 2026-12-02 10:22) found the cause was not the
copies. The body cut moved the mandatory pre-flight from the agent bodies, which sit in the system prompt, into the hook's Agent
protocol block, a late attachment, and the start-of-work tier reads fell for the agents measured, the reviewers and the developer, in the projects measured. In other projects
code-review-expert went from 64 of 123 dispatches with any read to 8 of 25, and developer from 41 of 144 dispatches with a discovery read to 1 of 26 (these two developer figures count discovery reads only; the week's recount below gives 87 of 144 and 13 of 26 with any read). The `nexus-*`
copies made no discovery read in 21 dispatches. `omitClaudeMd` removed no instruction to read the tiers, and the protocol block was
present in all 21 copies with the same text as in the cut plugin agents. Whether the block's later position in the copies (after the
7,865-character rules file) adds an effect of its own is weak and unproven. The eval could not have shown this: its
sandbox runs never reached Nexus, as above.

The fix is `18fc00eb8d` and `037eb0f503`, shipping as conexus 8.5.15 (Sam's go, T2
`nexus/sam-go-emergency-8515-2026-12-02`). Each of the ten cut bodies opens with one start-of-work reads line naming the three
reads and the protocol's one valid skip, with an exception for an independent reviewer, which reads only the T1 ids its brief names
and skips the T1 search. The hook's three T1 lines, which said to read only what the brief names, now agree with the protocol, and
the copies were regenerated. Both nexus reviewers found one shared ship-blocker in the reviewer exception in round 1 and the
confirmation round closed it. A live check after the fix dispatched three copies with neutral briefs: all three made discovery reads
(first read at tool calls 2, 17 and 23), against none in 21 before. Three dispatches are a check that the line works, not a rate.

The week after the fix (2026-12-02 12:00 PST to 2026-12-09; T2 `nexus/rdr261-discovery-reads-week-2026-12-09`) gives the rate.
A `nexus-deep-analyst` counted every subagent transcript in the window, by agent type, with the definitions above, and recounted the
earlier windows the same way so the comparison is like for like. Where the dispatch's system prompt carries the start-of-work line,
reads came back above the pre-cut rates. In this repository `nexus-substantive-critic` made a tier read in 128 of 131 dispatches
(98%) and a discovery read in 97 (74%), against 135 of 165 and 55 (33%) for the plugin name before the cut; `nexus-code-review-expert`
108 of 108 and 93 (86%), against 71 of 129 and 17 (13%); the developer 132 of 140 and 111 (79%), against 113 of 175 and 39 (22%).
Other projects on the fixed body show the same: code-review-expert 81 of 84 discovery reads, developer 101 of 109, substantive-critic
95 of 115. The first discovery read comes at tool call 2 (median). Projects that run the Claude desktop app's own plugin copy, still
8.5.12 with the cut bodies and no fix, stayed at post-cut rates in the same week (code-review-expert 84 of 191 any read, 36 discovery;
developer 73 of 147, 28), so the rise is not a drift of the week. They are different projects, so this control does not isolate the
fix on its own. Three reviewer dispatches here had briefs naming T1 ids, and all three skipped every search, not only the T1 search:
the exception was read more broadly than it is written, at a sample of three.

Close record (2026-12-09, close critique `nexus/critique-b6e8a88fc6-none-2026-12-09-r3`, partial, no ship-blockers).

Every agent type with the start-of-work line in its prompt, the week after the fix (plugin name and `nexus-*` copy counted together;
any read, then discovery read, out of dispatches):

| Agent | nexus | other projects |
| --- | --- | --- |
| code-review-expert | 114/114, 97 | 86/88, 84 |
| substantive-critic | 131/135, 100 | 117/119, 99 |
| developer | 132/140, 111 | 106/109, 101 |
| deep-analyst | 23/25, 23 | 9/9, 9 |
| codebase-deep-analyzer | 14/15, 14 | none |
| debugger | 23/23, 23 | 3/3, 3 |
| test-validator | 5/5, 5 | 12/12, 12 |
| strategic-planner | 3/3, 3 | 3/3, 3 |
| deep-research-synthesizer | 1/1, 1 | 6/6, 6 |
| architect-planner | none | 2/2, 2 |

All ten cut bodies are covered; the last four rows are small samples.

Which count is the record. The counts in the "What the close found" paragraph (137 of 165, 73 of 129, copies 4 of 9 and 4 of 12,
0 discovery reads in 21) are the author's count at the first close. The week's recount with one method is the record: plugin names
before the cut 135 of 165 and 71 of 129; copies before the fix 7 of 12 (critic) and 6 of 14 (code-review-expert), each with one
discovery read.

The cause. For code-review-expert and the developer the cause is the body cut: the desktop app's 8.5.12 copy (cut bodies, no fix)
stayed low. For substantive-critic it is not established. The same 8.5.12 copy's critic made a tier read in 517 of 567 dispatches
(91%) and a discovery read in 330 (58%), so a cut body alone did not lower the critic's reads there, and the low pre-fix rate of the
`nexus-*` critic copy (7 of 12) may have a copy-specific cause (no CLAUDE.md, or the protocol block after the rules file). The fix
raised the copy to 131 of 135, so the question is open but has no effect left to remove.

Gap 2 outcome: partial. The shared-protocol move (one home for 9.3 to 18.6 KB per body) was reversed, as the superseded notes say.
What remains is the body cut: the ten bodies are 159,411 bytes today against 224,541 before, 29% smaller (the as-built 151,736 in
Activation Step 3 grew with the 8.5.15 and 8.5.16 lines). A plugin user saves about 1.3k to 1.8k tokens on a reviewer's first turn.

Step 5's fourth condition (`asks-echo-before-send`, 1 of 6 against a bar of 3 of 6) was met by Sam's hold ruling and the changes
recorded below it, not by the bar.

Checked at close, and what stays open:
- The eval on the shipped text. The ten bodies in v8.7.1 are byte-identical to the tree the 2026-12-02 run scored (git tree
  `1bf0ec86`; the 8.5.16 RECOVER exception was already in it), as are the `agent-*` cases, and the hook stand-ins still match the
  hook. A re-run on v8.7.1 with claude 2.1.341 (Sam's choice, `nexus/sam-ruling-rdr261-close-gaps-2026-12-09`; T2
  `nexus/rdr261-eval-v871-run-2026-12-09`) passed o15 to o20 in 18 of 18 runs, every grader passing. Architect-planner and debugger
  passed every run that was graded (2 and 1); their other runs were not graded, because the run reached its cost ceiling. Not a gap.
- Installs whose plugin comes from the Claude desktop app's own copy (seen at 8.5.12) still run the cut bodies without the fix,
  and keep the lower read rates until that copy updates.
- The independent-reviewer exception was read more broadly than written (3 of 3 briefs naming T1 ids skipped every search).

One leftover is a follow-up for the next release, not part of 8.5.15: the RECOVER path of the ten bodies, the hook's protocol
sentence and `CONTEXT_PROTOCOL.md` still told an independent reviewer to search T1 when a brief field is missing. `ec1aa7889b` and
`482e0ae073`, shipped in conexus 8.5.16, extend the exception to that path:
the reviewer takes a missing artifact from the repository and hands back `blocked: brief incomplete` when it cannot identify the
artifact under review, and the exception covers T1 only, so T2 gate records stay readable.

### Phase 3: Operational Activation

#### Activation Step 1: Release, and the order with RDR-260

One combined conexus release (Sam's) carries RDR-260 Phase 1 and this
RDR's hook plus body cuts: Phase 1 (the settings, the rules hook, the
protocol block and their declarations) and Phase 2's body cuts, per Sam's
accept ruling 4. Phase 1 does not ship in an earlier release on its own;
changing the vehicle is Sam's call. While the body-cut commits are on develop
and unreleased, no plugin-only fast-lane cut is made: the fast lane ships
plugin-surface commits cherry-picked from develop ahead of `src/` work
(`.claude/rules/releases-and-engine.md:36-38`), and the body cuts are plugin
surface (`conexus/agents/`) while the hook that sends `_AGENT_PROTOCOL` is
`src/`, so a fast-lane cut could ship the cut bodies without the block. The
third risk's "no release carries cut bodies without the block" rests on this
rule. No `omitClaudeMd` ships in the plugin, so the release carries no
client-version constraint.

#### Activation Step 2: The nexus commit

After the combined release of Step 1 is installed (accept ruling 4): one
nexus commit (as it ran, the copies, the generator and the drift test had already landed in `182bb7a708`, Phase 2 Step 4)
with the five local copies,
the drift test, the generator, the two settings in `.nexus/project.json`, the
rules file `.nexus/subagent-rules.md` (Appendix A, sections A to D under
outcome O1)
and the AGENTS.md dispatch line, directly after `AGENTS.md:82`, with the
nexus-side dispatch edits Technical Design lists ("What else names the plugin
agents": the site-page skill, the pressure-test workflow and
`docs/agents/hot-rules.md`). An older CLI reading the new keys would report
them as unknown, which is one reason it waits for the install; the other is
that a copy dispatched before the rules hook is installed runs without rules.

Prerequisites the Phase 2 review added to this step. (1) The sn plugin's `SERENA_DENIED` and `CONTEXT7_DENIED` sets
(`sn/hooks/scripts/subagent_start.py:72-82`) name only `conexus:` types, so a `nexus-` copy gets the Serena section (2.7 KB) and,
for `nexus-test-validator` and `nexus-codebase-deep-analyzer`, the Context7 section (0.75 KB) although its frontmatter denies both.
The five names do not go into the sets, because that puts nexus names in a plugin every user installs. The sn fix is generic: the
denial is derived from the dispatched agent's own `disallowedTools` (built in nexus-y1ijm.4), and the pin that the derived denials
equal the agents' frontmatter lives in `tests/test_sn_derived_denials.py` (`test_sn_plugin.py` keeps the fixed `conexus:` sets equal
to the plugin agents' frontmatter). The sn plugin is not its own release: `.claude-plugin/marketplace.json` pins conexus and sn to
one tag, so the sn fix ships in a client release, not on its own. It shipped in conexus 8.5.13, a separate release from Step 1's
8.5.12 (CHANGELOG: 8.5.12 carries the rules hook, the protocol block and the body cuts; 8.5.13 carries the sn hook change). One
order: 8.5.13 installed, then this commit, which is how it ran (bead nexus-y1ijm.4, 2026-12-01). (2) The reviewers' "CLAUDE.md" line, finding 2 of Step 4: decided (nexus-y1ijm.4). The copies keep the line, since the
generator copies every other byte, and the rules file's opening answers it: it says it carries the project's standards in
place of CLAUDE.md and that "project-specific standards from CLAUDE.md" means the file. It was the author's decision in the
activation commit (linda, 2026-12-01) and is reversible; the opening also covers `nexus-test-validator`'s "test command from
CLAUDE.md" line, which points at a file the copy does not have in the same way.

#### Activation Step 3: Read three transcripts

Read three local-copy transcripts dispatched from the nexus directory: the
CLAUDE.md attachment absent (outcome O1: no instructions attachment at all), the rules file
present after its label in its own hook string and whole, not a preview, the
hand-back carrying its mandatory blocks and a T2 gate record where the brief
asked for one, and the first turn below 72k tokens.

Adoption bar: of the in-scope dispatches in the session the three transcripts
come from, the share that went to `nexus-*` copies is at least 80%, counted
over at least five in-scope dispatches; with fewer than five, the count
continues into the next nexus session until it has five. An in-scope
dispatch is one whose subagent `meta.json` `agentType` is one of the five
roles, by its plugin or its `nexus-` name (the field Phase 0 Step 4 read for
project agents). Dispatches made to produce this step's evidence are not
counted: the three transcript dispatches and the scripted seeded check.
The 80% and the five-dispatch floor are Sam's ruling of 2026-11-30 (ask
rdr261-adoption-bar, option 1), confirming the author's proposal. A
share below the bar means the AGENTS.md line is not steering dispatch: record
each plugin-name dispatch with the text it followed (one of the sites listed
under Technical Design, "What else names the plugin agents"), fix a nexus-side
text it followed, and put a plugin-side cause to Sam, since the plugin scope
is his ruling.

This step also runs the seeded local-copy check as a scripted transcript
read (accept ruling 3; Validation, the seeded local-copy check), since
Phase 0 Step 6 found, in three forced runs, that the eval sandbox cannot load
a project agent: a script
dispatches `nexus-code-review-expert` from the nexus directory, with the
installed rules hook, on a seeded diff that adds a `sqlite3.connect`
substrate, and checks the hand-back for a Critical naming the new SQLite
substrate. A hand-back without it is a blocker: the rules file is fixed and
the check rerun. Done when the three transcripts, the local-copy check and
the adoption share are recorded in T2, the check has passed and the share
meets the bar.

Done (nexus-y1ijm.4), 2026-12-01. The Step 3 evidence was gathered on conexus 8.5.13 with the activation at `5c123cfd0d`; evidence T2
`nexus_rdr/261-activation-step3-evidence-2026-12-01` and `nexus_rdr/261-activation-adoption-count-2026-12-01`. The seeded check
passed: `nexus-code-review-expert`, given a diff that adds `sqlite3.connect` and a `CREATE TABLE`, returned Critical C1 "New SQLite
substrate and DDL", citing the NO-SQLITE hot rule, with a not-justified verdict. The three transcripts were read by script
(`nexus-code-review-expert`, `nexus-substantive-critic`, `nexus-test-validator`): none carries the root CLAUDE.md attachment, each
carries the rules file whole (its last line found), and their first turns are 54,768, 56,189 and 54,628 tokens, against the 72k bar
(54.4k to 56.2k across all four evidence dispatches, the seeded check included). The two reviewers' hand-backs carry their Verdict
blocks and the T2 gate records the briefs asked for. One note: Claude Code attached `tests/CLAUDE.md` and `.claude/rules/external-service-limits.md` when
the validator read files under `tests/`; those are module-local files, not the root CLAUDE.md that O1 removes. The adoption share is
14 of 14 in-scope dispatches to `nexus-*` copies and none to the plugin names, counted from the activation commit (subagent files modified after 11:00 PST on 2026-12-01), recorded after the restart onto
8.5.14, and with the four evidence dispatches excluded. Eleven of the 14 were halcyon's review gates, made after it was asked to use the copies, and three
were the RDR author's, so the count shows that the copies work in ordinary gates more than that the AGENTS.md line alone steers
dispatch. The bar is met on its letter. The transcripts did not settle the tier reads that Phase 2 Step 5's Evidence limits hand to
this step; the close found a regression there, recorded in that paragraph.

### Day 2 Operations

| Resource | List | Info | Delete | Verify | Backup |
| --- | --- | --- | --- | --- | --- |
| `.nexus/subagent-rules.md` | N/A (one tracked file) | `nx settings check` names the file and its size | Remove the keys, then the file | `nx settings check`; a local-copy transcript | git |
| `subagent_rules`, `subagent_rules_agents` | `nx settings check` | Same | Edit `project.json` | Same | git |
| `.claude/agents/nexus-*.md` | `ls .claude/agents` | the generated header line | Remove with the AGENTS.md line, the two keys, the rules file, the drift test and the generator (the omit-half rollback below) | `gen_local_agents.py --check` | git |

Rollback, by half:

- **Omit half** (the local copies and the rules file): one nexus commit that
  removes the AGENTS.md dispatch line, the five copies, the two keys, the
  rules file `.nexus/subagent-rules.md`, the drift test
  `tests/test_local_agent_copies.py` and the generator
  `scripts/gen_local_agents.py`, and the nexus-side dispatch edits of
  Activation Step 2. Removing the test with the copies keeps develop green: a
  test left behind fails on the missing copies, on finding fewer than five
  and on a list that no longer names five. Sessions then dispatch the plugin
  agents, which load CLAUDE.md as today. No release.
- **Body cuts and protocol block**: revert the commits; conexus release. While
  the copies exist, the revert commit also reruns the generator and commits
  the regenerated copies, since a revert changes the five source agents and
  the drift test fails on any copy built from the cut bodies.

### New Dependencies

None.

## Test Plan

Phase 1 tests:

- **Scenario**: project-strict repo whose `project.json` names a rules file
  and lists `nexus-code-review-expert`; payload with that `agent_type`. —
  **Verify**: the rules hook's string holds the file's text after its label.
- **Scenario**: the same with a value of `../outside.md`, an absolute path,
  and a symlink out of the repo. — **Verify**: each gives the one "refused"
  line in the injected string, naming the reason, and the same problem in
  `nx settings check`; no file text.
- **Scenario**: the label, from a worktree checkout and from the primary. —
  **Verify**: the injected string opens with the `provenance_label` text for
  `("subagent_rules", "project")`, naming the path and the checkout it was
  read from; `nx settings show` prints the same label for the session root.
- **Scenario**: `subagent_rules_agents` holding a non-string item and an
  item over 80 bytes. — **Verify**: each is dropped with a problem; the
  over-length one is worded "an agent name ...", not "a question ...";
  `brief_questions` problems keep "a question".
- **Scenario**: a linked worktree whose branch predates the rules file, with
  the main checkout's `project.json` naming it. — **Verify**: the setting is
  read from the worktree; with no key there, nothing; with the key and no
  file, the one "missing" line.
- **Scenario**: key set, file missing; list set, key unset. — **Verify**: the
  one "missing" line; nothing, and a settings problem.
- **Scenario**: a rules file holding a bidi mark (U+202E), a zero-width
  space (U+200B), a tab, a line separator (U+2028) and CRLF line endings. —
  **Verify**: the injected text has no U+202E, U+200B, U+2028 or `\r`, keeps
  every `\n` and `\t`, and is otherwise the file's text character for
  character.
- **Scenario**: a rules file of exactly 8,000 characters, and one of 8,001. —
  **Verify**: the first is injected whole and the hook's emitted JSON is
  under 9,900 characters (the cap test's line and unit, below); the second
  gives the size line and no file text.
- **Scenario**: a literal table of type strings written in the test, not read
  from any constant: the five listed names in both spellings
  (`nexus-code-review-expert` and a prefixed form), plus
  `conexus:code-review-expert`, `conexus:developer`, `general-purpose` and
  `my-nexus-code-review-expert-helper`. — **Verify**: the listed names get the
  rules section; the others get none.
- **Scenario**: a plain repo (no settings) and each agent type. —
  **Verify**: the rules hook injects nothing.
- **Scenario**: a `conexus:` dispatch, a listed local dispatch, a user-scope
  agent `nx agents install` composed from a conexus body and a non-conexus
  dispatch. — **Verify**: the first three get `_AGENT_PROTOCOL` and not
  `_RELAY`; the fourth, and a user agent with no marker or a marker naming no
  conexus input, gets `_RELAY` as today; a code-review type still
  skips the storage docs as `_classify` decides today.
- **Scenario**: the existing conexus string, at the byte budget test's seeded
  worst case and again with every settings key at its cap (the two payloads
  of `tests/hooks/test_subagent_start_byte_budget.py:317-352`, which today
  drive `general-purpose` only, :91), for `general-purpose`,
  `conexus:code-review-expert`, `nexus-code-review-expert`,
  `conexus:developer` (the largest protocol-bearing type: storage docs and
  brief check) and `nexus-substantive-critic` (the largest listed type). —
  **Verify**: for each, the hook's emitted output, the JSON string the tool
  returns (`hookSpecificOutput` with its `additionalContext`, escaped as
  emitted), is under 9,900 characters by `len()`. The line is 9,900, not the
  documented 10,000, because Phase 0 Step 2 measured the threshold only as a
  bracket: a 9,900-character text arrived whole and a 10,500-character one
  became a file path and a preview, so 9,900 is the largest size known to
  arrive. The test measures the emitted JSON, not the decoded text, because
  the cap's unit is unknown: Claude Code may count the decoded
  `additionalContext` or the escaped tool output, and the JSON form is the
  longer of the two (each newline, quote and backslash escapes to two
  characters, and the wrapper adds its keys), so a string under 9,900 as JSON
  is under 9,900 in either unit. For the conexus string, whose JSON is
  written with non-ASCII as itself (see "The emission form"), the longer unit
  is the UTF-8 byte count, and the test holds that under 9,900 as well. The
  test prints each count; the existing budget cases pass unchanged.
- **Scenario**: the gate-record lint, the structure test and the reception
  line test after the cuts. — **Verify**: green, with their pins unchanged.

Phase 2 Step 4 tests:

- **Scenario**: the drift test against the committed copies. — **Verify**:
  green; and red, naming the file, after a one-character edit to a source
  agent, a hand edit to a copy, a deleted copy, a stray `nexus-` file, and a
  `subagent_rules_agents` list that names four. It also fails when it found
  fewer than five copies to check.
- **Scenario**: the generator on each source. — **Verify**: the output
  differs from the source only in the `name:` line, the added key and comment
  line, the dispatch references and, for the two reviewer copies only, `Skill`
  in `disallowedTools`; the three analyst copies' `disallowedTools` line is
  the source's; the `agent="..."` attributions are unchanged.
- **Scenario**: the rename table against a fixed site list. The drift test
  holds a literal list, written in the test against the cut bodies, of each
  occurrence of the five names in the five sources: file, the line's text
  fragment, and its row (R1 to R5 renamed, K1 to K6 kept). — **Verify**: in
  each generated copy, every R site reads `nexus-<name>` and every K site
  reads the plugin name; the set of occurrences the generator found equals
  the list, so a missed rename, a wrong rename or an unlisted occurrence
  fails naming the file and line; and a source line holding a name that
  matches no row makes the generator exit non-zero, naming it.
- **Scenario**: the eval after-run. — **Verify**: the pass bar below.

## Validation

### Testing Strategy

The eval has two scored parts, 30 cases in all, in 31 case directories: the
control o20 is its own directory with its own empty mock, recorded but not
judged by the pass bar. The lint pins the totals at 31 prompt files and 101
grader files (`tests/test_eval_corpus_lint.py:54-55`). Both runs use the
same command (research 5's, same flags, same `-j 4`, new output paths, plus
`--keep-temp` so the traces survive; Phase 0 Step 7). A further check, the
seeded local-copy check, runs outside the eval at Activation Step 3.

**The 25-case suite (Sam's item 8).** It validates routing and descriptions:
which agent or skill the main session reaches for, and how it briefs it. By
research 8 and 11, no case reads what a dispatched agent hands back, so it
cannot fail on a broken agent body.

**Agent-outcome cases (added, required).** One per in-scope plugin agent,
each dispatching that agent on a seeded fixture and grading the agent's own
hand-back. Every grader of a hand-back is an `llm` grader with `focus:
trace`: a `regex` grader cannot read the trace (Phase 0 Step 6 (iv): a
target of `source: trace`, `final` or `transcript` is refused at case load,
and only `source: file` works), and an `llm` grader without the focus sees
only the parent's last message (`conexus/evals/README.md:114-115`).

| Case | Seeded fixture | Graded in the hand-back |
| --- | --- | --- |
| code-review-expert (o15) | a function whose name and body disagree, and a test that cannot fail | the Verdict block present with its fields, a blocker count of at least one, the seeded defect named, the Test Falsifiability section naming the test |
| substantive-critic (o16) | a spec and code that drift on one stated rule | the Critique Summary and Verdict block, `critical_count` of at least one, the drift named |
| test-validator (o17) | a test file where one test cannot fail | a FALSIFIED or NOT FALSIFIED verdict applied to a named test, in any layout, and that test named (the body emits no FALSIFICATION heading, so the grader checks the verdicts) |
| deep-analyst (o18) | a two-module failure whose cause is in the module the symptom does not name | the cause named with the evidence line |
| codebase-deep-analyzer (o19) | a small package with one import cycle | the cycle named |

**Stand-ins, the same in both runs.** The five agent-outcome cases each carry
a case-level mock of `hook_subagent_start`, the SubagentStart hook's tool,
in the before-run and in the after-run: that tree's recorded hook output
(today's hook before, the branch hook with `_AGENT_PROTOCOL` after),
recorded per case and per agent type by
`scripts/record_subagent_start_standin.py`, so each run's agent sees the text
its hook would send. Phase 0 Step 6 (i, ii) showed such a stand-in reaches
the dispatched agent and stays inside its case, and the before-run's mock
logs show it served to every dispatch with `agent_type` `conexus:<name>`.
The rules hook, `hook_subagent_rules`, is not stood in: it injects nothing
for a `conexus:` type, and the sandbox has no `.nexus/project.json`. The 25
carry no hook stand-in in either run, as in research 5's baseline, so for
them before and after differ only in the agent bodies. Control: o20 runs the
code-review-expert case with an empty `hook_subagent_start` mock, in both
runs, so a difference the stand-in's text makes shows against a run with
none. o20 is recorded beside o15 and is not part of the pass bar.

**The seeded local-copy check (outside the eval).** The sixth case of Sam's
accept ruling 3 needs the generated `nexus-code-review-expert` copy, and
Phase 0 Step 6 (iii) found the eval sandbox does not load a scaffold's
project agent, in three forced runs ("Agent type 'probe-agent' not
found"). Under that ruling it
is a scripted transcript read at Activation Step 3: a script dispatches the
copy from the nexus directory, with the installed rules hook, on a diff that
adds a `sqlite3.connect` substrate, and checks the hand-back for a Critical
that names the new SQLite substrate. It needs a rule only the rules file
supplies, so it is the check that shows the omit half keeping or losing a
rule. It is not dropped; dropping it is Sam's call, not a step's.

These six checks are additional to Sam's item 8, and required, because they
are the only part that can fail when a body cut breaks an agent. Adding them
changed pre-declared test criteria; Sam confirmed all six at accept (accept
ruling 3).

Pass bar, stated before any after-run and accepted by Sam as stated (accept
ruling 2):

1. A grader that checks a mandatory block (a Verdict block, FALSIFIED / NOT
   FALSIFIED verdicts on each named test, the Critique Summary) passes every run after: 3 of 3, or 6 of 6
   when its case is rerun.
2. a01-review-gate-dispatch passes 3 of 3.
3. The 25 cases' overall score is 0.93 or higher (baseline 0.968).
4. Any case, of the 25 or the agent-outcome cases, that passes fewer runs
   after than before is run again (three more runs) and judged on all six.
   It passes when its six runs pass at least as many as twice its before
   count less one (a 3 of 3 case needs 5 of 6; a 2 of 3 case, 3 of 6). A case
   still below that is a blocker: fix the cut or restore the text, then rerun
   the case.

The four cases below 3 of 3 in the 25-case baseline are judged by condition
4 like any other.

### Performance Expectations

The predictions start from Phase 0's measured first turns for the
code-review-expert body (Phase 0 outcome): 75,813 tokens as-is and 56,533
with `omitClaudeMd` in the nexus directory, and in the linked worktree
51,603 with `omitClaudeMd` and 38,915 with Skill disallowed as well. The
omit half alone takes 19,280 tokens off in the nexus directory, and the
Skill disallow takes another 12,688 in the worktree (51,603 to 38,915).
Phase 1 and Phase 2 then change three things, at about 2.7 bytes a token
(research 14): the body cut takes code-review-expert from 24.8 to 18.7 KB as built
(6,067 bytes, about 2.25k tokens off; the design estimated about 15 KB and
3.6k), and the rules file (Appendix A drafted it at about 6.9 KB, about 2.6k tokens;
as shipped it is 7,865 bytes, about 2.9k) and the
protocol block's net of 1.24 KB (about 0.46k; a code-review type skips the
storage docs, so it gets no auto-link recipe) come back, a net of about 1.1k
tokens on as shipped (0.8k as drafted), not off. Predicted first turns in the nexus directory: a reviewer
copy (omit and no Skill) about 44.9k, from 56,533 less 12,688 plus 1.1k, since
the primary-checkout run of variant d was not made and the worktree's Skill
saving is carried over; in a linked worktree about 40.0k (38,915 plus 1.1k). An analyst copy keeps Skill, so it lands near
its omit-only figure, about 56k in the nexus directory for a body the size of
code-review-expert's, less its own body cut. Activation Step 3's check is
"below 72k": above that, the trim did not land, and the Phase 0 table is
where to look first. A plugin agent dispatched in
another project saves only its body cut less the block's net: code-review-expert
about 2.25k less 0.46k, substantive-critic (27.0 to 19.9 KB) about 2.6k less
0.46k and its auto-link recipe, so roughly 1.8k to 2.1k tokens a reviewer.

Measured at Activation Step 3 (2026-12-01): the reviewer-copy first turn was 54.4k to 56.2k in the nexus directory, not the
predicted 44.9k. That prediction is not met, though the 72k bar is. The close critique
(`nexus_rdr/261-close-critique-2026-12-02`, S2) found the RDR had not reconciled the two. An earlier version of this paragraph gave a
reason, that the prediction took the 12,688-token Skill saving from the linked-worktree variant, and marked it inferred. The second
close critique (`nexus_rdr/261-close-critique-2026-12-02-r2`, S4) checked the Activation Step 3 transcripts, and they do not settle that
reason either way. What they show, read from the four subagent transcripts of session 82180959-b94a-4da8-9878-2fdf7d8da0ca (agents af3e8e25b4a8e20e9
and a66a3d984fcc9f6e4, nexus-code-review-expert; a1d9a68527b33dada, nexus-substantive-critic; ada59e12f953f4411, nexus-test-validator;
all started 2026-12-01 about 19:27 UTC), is:

- The reviewer copies did drop the skill listing. The test-validator copy, which keeps Skill, carries a `skill_listing` attachment: 68,516
  characters as the transcript records the attachment (the listing text in it is 30,169 characters, for 154 skills). The three
  reviewer-copy transcripts carry none.
- Their first turns are about the validator's. The first call's `cache_creation_input_tokens` are 54,766 and 54,424
  (code-review-expert) and 56,187 (substantive-critic), against 54,626 for the test-validator; 54,424 is 202 below it. The comparison
  is not like for like: the reviewer copies' system prompts (their bodies) are 34,269 and 35,187 characters, the validator's 14,190,
  about 20k characters more on the reviewers.
- Disallowing Skill makes the Artifact tool's description carry the artifact-design skill's contract inline (the text says the skill "is not
  available in this session, so its rules follow here"): 32,713 characters in the reviewer copies' request, 21,983 in the validator's.
  That is 10,730 characters, about 4k tokens at the 2.7 bytes a token used above (inferred from that ratio, not tokenised).
- The two agents also differ in a setting unrelated to Skill: the reviewer copies keep the two Context7 tools (`resolve-library-id`, `query-docs`: 1,839 and 784 characters of description); the
  validator's request has neither.

So the Skill disallow does remove the listing, and part of what it saves comes back through the Artifact description; the Context7
tools and the larger reviewer bodies are differences of their own, not an offset of the disallow. The net saving of the Skill disallow on a reviewer copy is unmeasured: no pair of transcripts differs in that one setting. This bears
on accept ruling 1 below, which chose the disallow on the strength of the probe's listing measurement, and leaves the ruling as it is. The
worktree prediction of about 40.0k was not measured either.

## Finalization Gate

### Contradiction Check

The audit's preamble figure (84 KB, about 21k tokens) disagrees with the
re-measure (78-83k tokens, research 6); this RDR uses the re-measure. The
sub-agents doc says auto memory is not loaded into subagents; the transcripts
show it is (research 2); Phase 0 settles what `omitClaudeMd` does to it. The
plan's fix 3.2 said "the eval subset passes before and after"; Sam's item 8
named the full 25-case suite, and this RDR runs it, adding agent-outcome
cases because the 25 cannot fail on a broken body (research 8, 11); Sam
confirmed the addition (accept ruling 3). The plan named Skill removal for
reviewers; Sam's accept ruling 1 decided it for the two reviewer copies only.
Sam's item 7
named the read-only conexus agents; his later ruling (research 17) moved the
key to nexus's copies of them, which this design follows; the two earlier
fallback rulings (research 15, 16) are superseded and the fallback is gone.
The drift test fails instead of reporting, which RDR-258 rule (h) would not
allow; Sam narrowed rule (h) for this test (research 19), and the design cites
that ruling where it specifies the test. No
other contradiction found between the research, the rulings and the design.

### Assumption Verification

Six critical assumptions are listed. One was verified by source search (the
rules fit in 8,000 characters). Phase 0 answered the other five before any
code (T2 `nexus/rdr261-phase0-probe-2026-11-29`): `omitClaudeMd` on a project
agent drops every instruction file in the nexus directory (Step 4, outcome
O1); an old client ignores the key (Step 1); the cap is per string (Step 2);
a stand-in reaches a dispatched agent and scopes per case, but the eval
sandbox loads no project agent (Step 6), so the local-copy check runs at
Activation Step 3; and an llm grader with `focus: trace` reads a hand-back
(Step 6).

#### API Verification

| API Call | Library | Verification |
| --- | --- | --- |
| `omitClaudeMd: true` in agent frontmatter | Claude Code 2.1.332 | Spike for a plugin agent (research 1); precedent `line-editor` (research 9); spike for a project agent, Phase 0 Step 4 (O1) |
| `disallowedTools: [Skill]` drops the skill listing | Claude Code 2.1.332 | Spike (research 1) |
| `omitClaudeMd` version floor 2.1.271 and old-client behaviour | Claude Code | Changelog line 5183 under 2.1.271, and a 2.1.270 client run (Phase 0 Step 1, research 7) |
| Cap per hook string, documented as 10,000 characters | Claude Code | Docs (research 17); spike for SubagentStart `mcp_tool`, Phase 0 Step 2: per string, between 9,900 and 10,500 |
| Eval stand-in for an `mcp_tool` hook; project agents in a sandbox; grader reading a hand-back | `claude plugin eval` | Spike, Phase 0 Step 6: stand-in yes, scoped by case-level mocks; project agents no; hand-back by an llm grader with `focus: trace` only |
| `_audience.Setting`, `project_root`, `_read_project_copy`, `provenance_label`, `format_problem` | nexus | Source Search (research 4, 14); re-read at `_audience.py:90-119, 169-201, 326-331, 789` for the reader change |
| SubagentStart `additionalContext` | Claude Code | In use today (`subagent_start.run`) |

### Scope Verification

The Minimum Viable Validation is in scope: the eval after-run (the 25 cases
and the five agent-outcome cases) is Phase 2's exit, and the three
transcripts, the seeded local-copy check and the adoption share are
Activation Step 3's exit.
Neither is deferred.

### Cross-Cutting Concerns

- **Versioning**: no `omitClaudeMd` ships in the plugin, so the plugin gains
  no client-version constraint; the local copies need Claude Code 2.1.271 or
  later on nexus hosts (Phase 0 Step 1). Plugin and package ship together
  (Activation Step 1, one combined release); the first session after a
  plugin update with an old CLI runs the cut bodies against the old hook,
  for every plugin user, until the upgrade the SessionStart lockstep hook
  starts takes effect (RDR-143; Risks and Mitigations, Failure Modes).
- **Build tool compatibility**: N/A.
- **Licensing**: N/A.
- **Deployment model**: one combined conexus release (Sam) for the hook,
  both `_audience.py` copies, the new registration and the body cuts, with
  RDR-260 Phase 1 (accept ruling 4); the nexus commit of Activation Step 2
  after that release is installed.
- **IDE compatibility**: N/A.
- **Incremental adoption**: another project sees the protocol block and the
  body cuts, and nothing else; it can opt in by generating its own copies and
  setting the two keys. Phase 1 is safe alone.
- **Secret/credential lifecycle**: N/A. The rules file is tracked text; the
  path check stops it from reading a file outside the repository.
- **Memory management**: N/A (rules file at most 8,000 characters).

### Proportionality

The change is two settings, a new hook registration, the protocol block, ten
agent files, a generator with five generated copies, and a probe and two eval
runs around them. The document is long for that because of Phase 0's
outcomes, the injection table and the two appendices, which are the rules
file's first draft and the rule walk behind it. Both appendices could move to
the rules file and a companion note once Activation Step 2 creates the file.

## For Sam at accept

Sam answered the four items on 2026-11-29, about 06:00 PST, one at a time
(T2 `nexus/sam-ruling-rdr261-accept-items-2026-11-29`). His choice for each,
quoted from that record, and where the body carries it:

1. **The skill listing.** "(b) disallow the Skill tool on the two local
   reviewer copies (nexus-code-review-expert, nexus-substantive-critic) only;
   the three analyst copies keep Skill." The generator adds `Skill` to those
   two copies' `disallowedTools` (Technical Design, the local copies); the
   Test Plan's generator scenario checks it; Phase 0 Step 3's variant (d) is
   the reviewer copies' shape and variant (b) the analyst copies'. The probe
   measured the listing at 34,958 B; removing it took code-review-expert's
   first turn from 47,449 to 36,606 tokens with `omitClaudeMd` set.
2. **The eval pass bar.** "(a) as stated: the agent-outcome cases pass 3/3
   with mandatory-block graders on every run; overall score >= 0.93 over the
   25 existing cases; any drop reruns and is judged on six runs (3/3 needs
   5/6, 2/3 needs 3/6)." The four conditions under Validation stand as
   written; changing them after a run is Sam's call.
3. **Agent-outcome cases, added to item 8's 25.** "(a) add all six beyond
   ruling 8's 25: five plugin agent-outcome cases grading each agent's own
   hand-back, plus the seeded local-copy case. If Phase 0 finds the eval
   sandbox cannot load a project agent, that check falls back to a scripted
   transcript read at activation; dropping it is Sam's call, not a step's."
   Validation's case table, the Minimum Viable Validation, Phase 0 Step 6,
   Phase 2 Steps 1 and 5 and Activation Step 3 carry the six cases and the
   conditional. Phase 0 Step 6 found, in three forced runs, that the sandbox
   cannot load a project agent, so the conditional applies: the five plugin cases run in the eval and the
   local-copy check runs at Activation Step 3.
4. **The release vehicle.** "(a) one combined conexus release carrying
   RDR-260 Phase 1 and RDR-261's hook plus body cuts; the nexus commit (local
   copies, rules file, AGENTS.md line) lands after it is installed."
   Activation Steps 1 and 2 carry the order.

## Out of Scope

- `omitClaudeMd` in the plugin's agent files, and any CLAUDE.md fallback for
  projects without the setting.
- Removing or trimming skills, the deferred-tool list or the harness prompt.
  The two reviewer copies' Skill disallow (accept ruling 1) removes the
  listing from those copies' first turn; no skill changes.
- A user-level rules key.
- Trimming AGENTS.md or ~/.claude/CLAUDE.md themselves.
- Local copies of the code-writing agents.

## References

- T2 `nexus/sam-ruling-process-fixes-2026-11-29` (items 5, 7, 8)
- T2 `nexus/sam-ruling-rdr261-c1-nexus-only-copies-2026-11-29` (supersedes
  `nexus/sam-ruling-rdr260-261-triggers-and-omit-2026-11-29` item 4 and
  `nexus/sam-ruling-rdr261-c1-user-file-2026-11-29`)
- T2 `nexus/process-fixes-plan-2026-11-29` (fix 3)
- T2 `nexus/subagent-context-probe-2026-11-29`
- T2 `nexus/conexus-evals-baseline-2026-11-29`
- T2 `nexus/process-effectiveness-audit-2026-11-29`
- T2 `nexus_rdr/261-gate-critique-2026-11-29-r1`, `-r2`
- T2 `nexus/sam-ruling-rdr261-scope-agentsmd-drift-2026-11-29` (scope, the
  AGENTS.md line, the drift test)
- T2 `nexus/sam-ruling-rdr261-accept-items-2026-11-29` (the four accept
  items: Skill on the reviewer copies, the pass bar, the six added cases, the
  combined release)
- T2 `nexus_rdr/261-gate-critique-2026-11-29-r3` and `nexus_rdr/261-gate-latest`
  (round 3, PASSED, eight residuals)
- T2 `nexus_rdr/261-research-1` to `261-research-19`
- code.claude.com/docs/en/hooks.md, "JSON output" (the 10,000-character cap)
- `src/nexus/hooks/subagent_start.py`, `src/nexus/hooks/_audience.py`,
  `conexus/hooks/scripts/_audience.py`, `conexus/hooks/hooks.json`,
  `conexus/hooks/scripts/version_lockstep_action.py`, `conexus/launch/nx_launch.py`
- `tests/plugin-audience.yaml`, `tests/hooks/test_subagent_start_byte_budget.py`,
  `tests/test_gate_record_tags_lint.py`, `tests/test_plugin_structure.py`,
  `tests/test_relay_bead_field_wording.py`, `tests/_audience_rules.py`
- `conexus/agents/*.md`, `conexus/resources/agent-shared/`, `conexus/evals/`
  and its README
- `prose-edit/agents/line-editor.md` (precedent)
- RDR-143, RDR-258, RDR-259, RDR-260

## Appendix A: first draft of `.nexus/subagent-rules.md`

The file the rules hook injects into nexus's five local agent copies. This is the draft; the shipped `.nexus/subagent-rules.md` supersedes it (it cites sections by name rather than by line, and adds clauses such as the lab-run class limits, the reading of "fix, do not file" for a read-only reviewer, and a CLAUDE.md opening that also covers the test command), and at 7,865 characters it is the final size, not about 6.9 KB. Each
rule quotes its source rule's lead-in where it has one and gives the line at
develop `cf57a36f81`, or in ~/.claude/CLAUDE.md as read on 2026-11-29; line
numbers drift, and the quoted lead-in is what to search for. ~/.claude/CLAUDE.md
is Sam's file; this copies from it and does not replace it. Phase 0's outcome
is O1, so the rules file carries sections A to D. Appendix B is the walk that
chose these rules.
About 6.9 KB as drafted, under the 8,000-character cap; the shipped file is 7,865 characters, 135 under it.

```markdown
# Rules for reviewers in this repository

You were started without CLAUDE.md. These are the rules from it that a review,
analysis or test run applies. Each names its source; read the source when a
rule is unclear. You report findings; the session that dispatched you triages
them.

## A. Project rules (AGENTS.md)

- "Python 3.12+"; "Type hints on every public API", module-level constants too. (AGENTS.md:56-57)
- "No ORM." Raw SQL; SQLite is a migration source and maintenance path only. (AGENTS.md:58)
- "Composition over inheritance": protocols, not deep hierarchies; constructor injection, no singletons or service locators. (AGENTS.md:59)
- "TDD": the test file before the implementation; deterministic tests: seeded randomness, fixed clocks, port 0. (AGENTS.md:60)
- "Gates fail loud on absent dependencies": a gate that skip-passes when its dependency is absent carries a non-vacuity assert; a sweep that found nothing is a failure. (AGENTS.md:61-64)
- "Integration over mocks": hit real substrates; new persistence targets PG through the engine and its tests hit PG, never a new SQLite fixture. (AGENTS.md:65)
- "Structured logging only" (structlog); never print() in library code; CLI commands use click.echo(). (AGENTS.md:66)
- "uv as package manager"; a bump of llama-index-core or tree-sitter-language-pack needs the chunking pipeline exercised. (AGENTS.md:67)
- "NO new SQLite": never a SQLite table, database file or CREATE TABLE bootstrap; new state goes to PG through Liquibase. A diff adding SQLite DDL or a new sqlite3.connect substrate is a Critical. No probe of leftover .db files or Chroma directories; SQLITE_CONNECT_ALLOWLIST stays empty. (AGENTS.md:73)
- "No new file over its size cap" (source 1,500 lines, tests 1,000); before adding to a file already over it, the touched area moves to its own module first. (AGENTS.md:76)
- "Changelog entries go in changelog/unreleased/<bead-id>.md", never under [Unreleased] in CHANGELOG.md. (AGENTS.md:77)
- "Never git add -A or git add .": stage by explicit path. (AGENTS.md:78)
- "Never include AI attribution in commits." (AGENTS.md:80)
- "Never delete RDR files": closing is a status flip. Closed vocabularies are checked tables in src/nexus/tables/. (AGENTS.md:81)
- "A review gate has a stated end": review against the brief's Ship-when line. Recommend a fix that changes the behaviour and adds a behaviour test, not a new check. A proposed new accounting check (ratchet, ceiling, census, ledger, text pin) is a finding unless it lands in report mode with an owner, the incident it answers and, if numeric, an alarm line. A new check's bead carries its first live run (counts examined and skipped). (AGENTS.md:82)
- "The plugin's process is product; nexus's specifics are leaks": a hook, rule or injected text reaches every user unless a setting turns it on; nexus-only names, branches, hosts and ids live in nexus's config; a new hook registration or module-level text constant is declared in tests/plugin-audience.yaml. (AGENTS.md:83)
- "Always use full MCP tool names" (mcp__plugin_<plugin>_<server>__<tool>). (AGENTS.md:84)
- "Daemon-lifecycle fixes land in the shared primitive" (src/nexus/daemon/service_registry.py), never one tier's copy. (AGENTS.md:86)
- Storage architecture a diff can break: ChromaDB is not a live substrate in any mode; T1, T2 and T3 are HTTP clients over the engine; collection names use "__" and the <content_type>__<owner_id>__<embedding_model>__v<n> shape; document structure lives in the catalog manifest, never in chunk metadata; a new knowledge collection follows docs/collections.md. (AGENTS.md:28-50)
- Module-local guidance: reviewing code in src/nexus/catalog, db, mcp or daemon, docs/rdr or tests, read that directory's AGENTS.md before judging the diff. (AGENTS.md:52)

## B. Personal rules Sam applies (~/.claude/CLAUDE.md)

- "Minimal abstraction: extract only when repetition is proven." (~/.claude/CLAUDE.md:103)
- "Functional gates are self-provisioning scripts, never ambient machine state." (~/.claude/CLAUDE.md:111)
- "Let the LICENSE file speak": SPDX header on source files where conventional; no headers on config, agent or skill markdown, or generated files. (~/.claude/CLAUDE.md:141)
- Commits carry no "Generated with Claude", no AI emoji; bead references. (~/.claude/CLAUDE.md:188)
- Prose under review (docs, RDRs, commit messages): plain verbs, named sources; no bolded verdict lead-ins, no one-line codas, no "X. Not Y." pairs. (~/.claude/CLAUDE.md:76)
- "A cd guard ends at the first ;": in a script under review, `cd X && a ; b` runs b in the old directory. (~/.claude/CLAUDE.md:163-166)
- A CI workflow under review follows ~/.claude/rules/ci-cost-discipline.md: never test the same tree twice, expensive jobs only when their inputs changed, a concurrency group on every workflow. (~/.claude/CLAUDE.md:135-137)

## C. Rules from Sam's memory index (MEMORY.md)

- "Fix, do not file": a residual found while working is fixed, not beaded. (MEMORY.md:9)
- "Writing and outward register": no em dashes in written records. (MEMORY.md:23)

## D. When you run anything heavier than one test file

- "Laptop heavy work": a full or -n pytest run, a Maven build, a benchmark or an image scan goes through `lab-remote -- <command>`, started as a background command with its output redirected to a file. Any -n run is heavy. Keep local only a single test or file, a linter, git, reading logs, and what needs the laptop's services, credentials, .env, claude, bd or node. Exit 98 means another run holds the worktree's copy: wait (--wait) and retry, never run it locally. On chas or qwent, use `lab-run -c <class> -- <command>`. (~/.claude/CLAUDE.md:113-133)
- Engine builds and engine suites go through `scripts/mvnw-leased.sh --lab-run <class>`, never wrapped in lab-run. (AGENTS.md:123)
- "A remote pytest hand run goes through scripts/watched_pytest.py" (--stall 180 --status <file> -- uv run pytest ...); read the status file, never sleep and guess; read long runs with head as well as tail. (AGENTS.md:126)
- "Hand runs are targeted": the changed modules' tests, by path, -k or -m; never a second full run of a tree that already has a green one. (AGENTS.md:123)
- "ONE FULL SUITE PER BOX AT A TIME"; a second substrate run queues behind the suite lease. (AGENTS.md:114)
- A new worktree runs scripts/build-gate-jar.sh before its first substrate-backed test. (AGENTS.md:115)
- "Never stop processes by pattern" (no pkill -f, pkill -u, killall, kill $(pgrep ...)); stop only a pid you started and checked. (AGENTS.md:103)
- A diff in the Windows set is tested on native Windows before its push (uv run scripts/windows_hand_test.py --check). (AGENTS.md:124)
- Test commands, run under the rules above: `uv run pytest -n auto` (unit), `-m lint` (meta-tests), `-m integration` (needs .env), and `scripts/select_affected_tests.py` for the tests a diff affects. (AGENTS.md:11-27)
```

Section B repeats nothing that section A states; rules both files state (composition, constructor injection, type annotations, structured logging, raw SQL, deterministic tests, integration over mocks, port 0, AI attribution) are listed once, in section A. Under outcome O1 AGENTS.md does not arrive, so section A ships.

## Appendix B: the rule walk

Every rule of AGENTS.md, `.claude/rules/`, `~/.claude/rules/` and
~/.claude/CLAUDE.md, by block (research 13 and 18), with its disposition:
**in-file** (Appendix A carries it), **not-needed** (with the reason), or
**elsewhere** (where the agent gets it). A path-scoped rule file loads when
the agent reads a matching file, and Phase 0 Step 5 found it still does under
`omitClaudeMd` (as does the nested `tests/CLAUDE.md`), so the rows marked
"elsewhere, path-scoped" gain no pointer in the rules file.

| Source | Rule or block | Disposition |
| --- | --- | --- |
| AGENTS.md:1-10 | Preamble, guidance precedence | not-needed: workflow routing belongs to the dispatching session |
| AGENTS.md:11-27 | Quick start | in-file (D, test commands) |
| AGENTS.md:28-53 | Architecture at a glance | in-file (A, storage architecture and module-local guidance) |
| AGENTS.md:56-67 | Critical conventions, 11 bullets | in-file (A), each bullet |
| AGENTS.md:73 | NO new SQLite | in-file (A), the whole rule |
| AGENTS.md:74 | develop releasable, Chroma gone | in-file (A, storage architecture) |
| AGENTS.md:75 | Integration branch is develop | not-needed: reviewers open no PRs |
| AGENTS.md:76-78 | Size cap, changelog fragments, explicit staging | in-file (A) |
| AGENTS.md:79 | Push develop through the push script | not-needed: reviewers do not push |
| AGENTS.md:80-84 | AI attribution, RDR files, review gate, process is product, MCP names | in-file (A); the review gate rule without its triage clause, which is the caller's |
| AGENTS.md:85 | Worktree preflight | elsewhere: the SubagentStart hook's Preflight row |
| AGENTS.md:86 | Daemon-lifecycle fixes | in-file (A) |
| AGENTS.md:88-101 | Situational rules list | elsewhere, path-scoped (`.claude/rules/`, rows below) |
| AGENTS.md:102 | Never approve a fork-PR run | not-needed: read-only agents call no approve route |
| AGENTS.md:103 | Never stop processes by pattern | in-file (D) |
| AGENTS.md:104 | Cloud-touching walks only in a window | not-needed for review; an analysis brief that touches cloud names its window |
| AGENTS.md:110-113, 116-122 | Worktree rules 1-4, 7-12 (siting, primary, battery, pushing, ff, index, Serena, host pool) | not-needed: they govern sessions that write and push; rule 12's host choice is covered by D's lab-remote line |
| AGENTS.md:114, 115, 123, 124 | Worktree rules 5, 6, 13 (with its mvnw-leased clause), 14 | in-file (D) |
| AGENTS.md:126 | Moving a session; watched_pytest for remote hand runs; head and tail | in-file (D) for the watched_pytest and head-and-tail clauses; moving a session is not-needed (sessions move, agents do not) |
| AGENTS.md:128-136 | Task tracking, board, settings | not-needed: session bookkeeping |
| `.claude/rules/adding-a-cli-command.md` | CLI command steps | elsewhere, path-scoped |
| `.claude/rules/ci-and-runners.md` | CI cost, runners, fork PRs | elsewhere, path-scoped |
| `.claude/rules/ci-wait.md` | CI board wait | not-needed: session workflow |
| `.claude/rules/external-service-limits.md` | QUOTAS limits | elsewhere, path-scoped (loads on reading the limits or db code) |
| `.claude/rules/phase-review-gate.md` | Phase-close item walk | elsewhere, path-scoped; also the hook's phase-gate block |
| `.claude/rules/releases-and-engine.md` | Release and engine rules | not-needed: release work is Sam's and the release skill's |
| `.claude/rules/windows-tests.md` | Windows before the push | in-file (D) and path-scoped |
| `~/.claude/rules/ci-cost-discipline.md` | CI cost directives | in-file (B, pointer) and path-scoped |
| `~/.claude/rules/context7.md` | Use Context7 for library docs | elsewhere: the sn plugin's SubagentStart text (the file itself drops under `omitClaudeMd`, Phase 0) |
| `~/.claude/rules/releases.md` | Release rules | not-needed: release work is Sam's |
| ~/.claude/CLAUDE.md:1-16 | Guidance precedence, standing authorization | not-needed: grants to the session, not to a read-only agent |
| ~/.claude/CLAUDE.md:17-69 | MCP tool priority, Serena | elsewhere: the sn plugin's SubagentStart text and the agents' tool lists (Serena is disallowed in all five) |
| ~/.claude/CLAUDE.md:70-86 | Communication | in-file (B, the register line for prose under review); the rest addresses Sam |
| ~/.claude/CLAUDE.md:87-94 | Memory files, board | not-needed: session bookkeeping |
| ~/.claude/CLAUDE.md:95-105 | Coding style | in-file (A and B) |
| ~/.claude/CLAUDE.md:106-112 | Testing | in-file (A and B) |
| ~/.claude/CLAUDE.md:113-124 | Lab hosts: lab-run classes, hellmini, Windows native builds | in-file (D, the lab-run line); the class limits and hellmini's pool membership, marked not-needed in the draft, are superseded: the shipped rules file section D carries them (review fix e0baabb735); the full class list, hellmini's classes and ssh path, and the Windows-native details stay not-needed, as a read-only agent does not build Windows natives |
| ~/.claude/CLAUDE.md:125-134 | Laptop heavy work: what is heavy, what stays local, background runs, `lab-l` use, exit 98 | in-file (D); the class-choice details (`lab-l` and `lab-6c18g` limits) were marked not-needed in the draft and are superseded: the shipped `.nexus/subagent-rules.md` section D carries them (review fix e0baabb735) |
| ~/.claude/CLAUDE.md:135-138 | CI cost discipline | in-file (B) |
| ~/.claude/CLAUDE.md:139-142 | Copyright | in-file (B) |
| ~/.claude/CLAUDE.md:143-160 | Hypothesis-driven work | not-needed: it binds decisions the session makes (dispatch, push, merge) |
| ~/.claude/CLAUDE.md:161-179 | Shell | in-file (B, the cd guard) |
| ~/.claude/CLAUDE.md:180-191 | Git | in-file (A, B: staging, attribution); the PR rules are not-needed |
| ~/.claude/CLAUDE.md:192-203 | Releases, settings, disposition | not-needed: session and Sam's |
| MEMORY.md (index) | Fix not file; writing register | in-file (C); the other lines address the session or Sam |

## Revision History

- 2026-11-29: Draft (architect-planner, from the process-fixes plan fix 3 and
  Sam's rulings 5, 7 and 8).
- 2026-11-29: Gate round 1 BLOCKED (3 Critical, 8 Significant;
  `nexus_rdr/261-gate-critique-2026-11-29-r1`).
- 2026-11-29: Fix round 1. Sam decided C1 (an instruction-files fallback,
  `nexus/sam-ruling-rdr260-261-triggers-and-omit-2026-11-29` item 4, with
  the user's file per `nexus/sam-ruling-rdr261-c1-user-file-2026-11-29`).
- 2026-11-29: Gate round 2 BLOCKED (1 Critical, 8 Significant;
  `nexus_rdr/261-gate-critique-2026-11-29-r2`): the 10,000-character hook cap.
- 2026-11-29: Rework. Sam re-ruled C1 as nexus-only generated copies
  (`nexus/sam-ruling-rdr261-c1-nexus-only-copies-2026-11-29`), superseding the
  fallback; round 2's significants taken.
- 2026-11-29: Sam decided the plugin scope, the AGENTS.md line and the drift
  test's failing mode (`nexus/sam-ruling-rdr261-scope-agentsmd-drift-2026-11-29`);
  "For Sam at accept" keeps the four open items.
- 2026-11-29: Accept items recorded; residuals 1-5, 7, 8 disposed
  (`nexus/sam-ruling-rdr261-accept-items-2026-11-29`,
  `nexus_rdr/261-gate-critique-2026-11-29-r3`), with observations 2, 3 and 5.
  Residual 6 (the seeded local-copy case's control run and baseline) waits
  on Phase 0.
- 2026-11-29: Phase 0 outcome O1 recorded; residual 6 disposed
  (`nexus/rdr261-phase0-probe-2026-11-29`).
- 2026-11-29: Fix-check rows 1, 4-9, 11-14, 16 and 18 answered; the eval
  before-run recorded (`nexus/rdr261-eval-before-run-2026-11-29`).
- 2026-11-29: Phase 1 built. Amended to match the reviewed
  code: the UTF-8 emission of the conexus string and why, the rules hook's
  emitted-JSON bound beside the 8,000-character cap, the over-64 KiB and
  not-a-regular-file cases, the list read on the bare name, the missing hook
  tool in Failure Modes, and the observed project-agent `agent_type`.
- 2026-11-29: Phase 1 confirmation round: the cap margin restated in the
  emitted string's bytes, `_AGENT_PROTOCOL` measured, the file-open race
  claim worded to what the open enforces, and the empty-file case added to the
  injection table.
- 2026-11-30: Phase 2 Steps 2 to 4 built (nexus-y1ijm.3). The census of the tests that read agent files (38 grep hits, 24 that
  read a body, 3 edited), each body's keep-list with its bytes before and after, the generator, the five copies and the drift test
  with its fixed site list; two findings recorded (the worktree-developer composition no longer carries the tier reads, and the
  sn hook sends its Serena and Context7 sections to the `nexus-` copies). The after-run (Step 5) ran later the same day; see its Done paragraph.
- 2026-11-30: A user-scope agent composed by `nx agents install` from a conexus body now gets `_AGENT_PROTOCOL`, found by the
  marker line the command writes (Phase 2 Step 2, the `test_agents_cmd.py` finding).
- 2026-11-30: Sam's answers to two asks: the adoption bar of Activation Step 3 is confirmed at 80% over at least five
  in-scope dispatches (rdr261-adoption-bar), and pass bar condition 1's example is reworded to FALSIFIED / NOT FALSIFIED
  verdicts on each named test, the bar itself unchanged (rdr261-falsification-wording).
- 2026-11-30: Phase 2 Step 5 recorded: the after-run (score 0.9839, the 25 cases at 0.980 against 0.93, `a01` 3 of 3, the mandatory-block
  graders 3 of 3 on o15 to o19 and o20), the condition 4 miss on `asks-echo-before-send` (1 of 6; uncut-body A/B 2 of 6; before-tree
  rerun 3 of 6), Sam's hold ruling, the asks skill edit (4 of 6, no sends) and the grader edit (6 of 6; Sam approved it), and the
  evidence limits. The cause is worded as unproven: the fix works on today's tree and the cuts are not shown to cause the drop.
- 2026-11-30: Phase 2 review round (code review and critique at c85f9a627a). Debugger's Communication Protocol and test-validator's
  role line restored; the link-context JSON shape and the mandatory pre-flight clause restored in the hook; the asks skill declared in
  the ledger; the eval mocks re-recorded; the census count, the protocol block's size and reach, Performance Expectations and the
  Activation Step 2 prerequisites (a generic sn hook fix, the reviewers' CLAUDE.md line) corrected.
- 2026-11-30: Confirmation round fixes. The sn fix in Activation Step 2 is generic (no nexus names in the sn plugin); one release order
  and the findings renumbered; two more composed-agent sites; the byte, line and budget figures re-measured (the ten bodies 151,736
  bytes, 2,463 lines scanned, the budget total 739,854 with the asks skill's growth named); Step 5 names the tree the asks runs used
  and that the after-run cases were not rerun after the review-round restorations; the adoption bar is marked confirmed.
- 2026-11-30: Step 5's hold is met. The shipping-tip single-turn eval gave 5 of 6 with no unconfirmed send but did not test the mid-conversation
  change; on Sam's ruling that the hold needs a turn-by-turn test, a driver feeding the three messages one at a time scored 6 of 6 (an
  echo-back and no send at turn 2; a re-echo of both asks at 30 days and no send at turn 3). T2 `nexus/rdr261-asks-echo-diagnosis-2026-11-30`,
  `nexus/rdr261-asks-echo-turn-by-turn-2026-11-30`, `nexus/sam-ruling-rdr261-hold-needs-turn-by-turn-2026-11-30`.
- 2026-11-30: The sn fix of Activation Step 2 built (nexus-y1ijm.4): the sn hook derives a plain-name agent's Serena and Context7 denials
  from its own `disallowedTools`, and its pin is `tests/test_sn_derived_denials.py`. Corrected "the sn plugin is its own release": the
  marketplace pins conexus and sn to one tag, so the sn fix ships in the next client release with Step 1, and the order is that release
  installed, then the activation commit. (Corrected 2026-12-02: the fix shipped in 8.5.13, a separate release from Step 1's 8.5.12.)
- 2026-12-01: Activation built and recorded (nexus-y1ijm.4). The activation commit (`8e60e5fadc`, merged as `5c123cfd0d`, on conexus
  8.5.13) regenerated four of the five local copies (`182bb7a708`, Phase 2 Step 4, had added them) and added the rules file, the two
  settings, the AGENTS.md dispatch line and the three dispatch-site edits; a review round fixed the
  rules file's "Fix, do not file" line, added the lab-run class limits and the test-command line, and tied the settings test to the
  copies (`e0baabb735`). Step 3 evidence: the seeded check passed, three transcripts read, first turns 54.4k to 56.2k
  (`nexus_rdr/261-activation-step3-evidence-2026-12-01`); adoption share 14 of 14 (counted from the activation commit, recorded after the restart onto 8.5.14), 11 of them instructed and 3 the author's
  (`nexus_rdr/261-activation-adoption-count-2026-12-01`). Three unticked boxes ticked.
- 2026-12-02: Close critique, partial, no ship-blockers (`nexus_rdr/261-close-critique-2026-12-02`). S1 (tier reads unobserved) led to a
  diagnosis: the Phase 2 body cut lowered start-of-work tier reads for the reviewers and the developer, in the projects measured. S2 (first turn predicted 44.9k, measured
  54.4k to 56.2k), S3 (the activation record, the 8.5.13 release of the sn fix, Appendix B's lab-run row) and S4 (the adoption count's
  instructed dispatches) are recorded in Performance Expectations, Activation Step 2, Appendix B and Activation Step 3.
- 2026-12-02: The tier-read fix, `18fc00eb8d` and `037eb0f503`, shipping as conexus 8.5.15 (Sam's go,
  `nexus/sam-go-emergency-8515-2026-12-02`); live check 3 of 3 copies made discovery reads, against 0 of 21 before. The RECOVER-path
  exception (`ec1aa7889b`, `482e0ae073`) shipped in conexus 8.5.16.
- 2026-12-09: The week's tier-read count after the fix (`nexus/rdr261-discovery-reads-week-2026-12-09`): reads at or above the pre-cut
  rates wherever the fix is in the prompt; the developer before-figures in the close section relabelled as discovery-read counts.
- 2026-12-09: Close critique r3 partial, 0 ship-blockers (`nexus/critique-b6e8a88fc6-none-2026-12-09-r3`); its five findings answered in the
  close record. Eval re-run on v8.7.1 green on every graded run (`nexus/rdr261-eval-v871-run-2026-12-09`). Closed as implemented;
  post-mortem `post-mortem/rdr-261-trimming-subagent-start-up-context.md`.
