---
title: "Trimming subagent start-up context: omitClaudeMd on read-only agents, a project-named rules file, and agent bodies cut to their role"
id: RDR-261
type: Technical Debt
status: draft
priority: medium
author: Hal Hildebrand
reviewed-by: self
created: 2026-11-29
accepted_date:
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
below the file's frontmatter, which becomes the subagent's system prompt.
**CLAUDE.md** is the instruction file Claude Code loads into every session and
subagent: the user's `~/.claude/CLAUDE.md` and the project's (in nexus,
`CLAUDE.md` is a symlink to `AGENTS.md`). **MEMORY.md** is the user's auto
memory index for a project, which Claude Code loads as an attachment of type
`AutoMem`. **`omitClaudeMd: true`** is an agent frontmatter key that tells
Claude Code not to load CLAUDE.md into that agent. The **SubagentStart hook**
is the conexus hook that runs when a subagent starts and adds text to its
first turn (`src/nexus/hooks/subagent_start.py`, shipped in the PyPI package,
not the plugin). A **read-only agent** is one that reviews, analyses or
validates and does not write product code. **The eval suite** is
`conexus/evals/`, 25 cases run by `claude plugin eval`; an **agent-outcome
case** is an eval case whose graders read what a dispatched agent hands back.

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

#### Gap 3: The trim must not lose a rule a reviewer applies

Dropping CLAUDE.md from a reviewer drops the project rules it checks a diff
against, such as "no new SQLite" (AGENTS.md, hot rule at line 73, where a
violation is a Critical in review). This holds for every plugin user, not
only nexus: the frontmatter ships in the plugin (research 10). A cut is only
safe if every rule a reviewer applies still reaches it in every install, and
if the cut is measured by what the agents do, not by bytes.

## Relationship to Prior RDRs

Searched the RDR index for: subagent, context, preamble, agent body,
CLAUDE.md, SubagentStart, settings, audience, lockstep.

| Prior RDR | Relationship | What it means for this one |
| --- | --- | --- |
| RDR-259 (closed) | Origin | It made `.nexus/project.json` the place a project turns on plugin behaviour, with the rule that a hook's text reaches every user unless a setting turns it on. The rules file is a new project setting in its table (`_audience.SETTINGS`, in both copies of `_audience.py`), declared in `tests/plugin-audience.yaml`. Its rationale still holds and binds this design. |
| RDR-258 (accepted) | Precedent | Its rule (h): a new accounting check (ratchet, ceiling, census, text pin) lands in report mode with an owner. This RDR adds no accounting check; it is measured by eval cases and transcripts, and its one budget test case reuses the existing budget. |
| RDR-260 (draft, unpushed, branch `feature/git-guard-target-rule-rdr`) | Adjacent draft | The subagent git guard by resolved target. No shared code. The process-fixes plan has its fix 1.1 and this RDR's body cuts in one plugin release; see Activation Step 1. |
| RDR-215 | Precedent | It ported the SubagentStart hook to Python; the module docstring's "move, do not rewrite" rule governs any edit to its classification regexes. |
| RDR-143 | Precedent | The plugin and CLI version lockstep. An upgrade takes effect the next session (research 10), so the first session after a plugin update runs the new agent files against the old hook. |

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
- Item 7: `omitClaudeMd` on the read-only conexus agents (code-review-expert,
  substantive-critic, deep-analyst, codebase-deep-analyzer, test-validator),
  with the SubagentStart hook injecting a short rules file nexus names,
  including the personal rules from ~/.claude/CLAUDE.md that reviewers apply.
- Item 8: run the full 25-case eval suite before and after the agent-body
  cuts (option 2, not the planner's recommendation).

The first ruling did not settle what happens to plugin users outside nexus,
whose reviewers would lose their CLAUDE.md (round 1 gate critique, C1). Sam
settled it on 2026-11-29 (T2 `nexus/sam-ruling-rdr260-261-triggers-and-omit-2026-11-29`,
item 4, option 1): when a project sets no `subagent_rules`, the SubagentStart
hook injects the project's own CLAUDE.md and AGENTS.md to the `omitClaudeMd`
agents, so other plugin users lose nothing, and nexus gets the saving through
its rules file (research 15). He then confirmed that the fallback also
carries the user's own ~/.claude/CLAUDE.md (T2
`nexus/sam-ruling-rdr261-c1-user-file-2026-11-29`, research 16), so other
plugin users lose nothing and save nothing; only nexus saves.

### Technical Environment

- Claude Code 2.1.332 on the laptop. `omitClaudeMd` needs 2.1.271 or later
  (research 7, documented, not tested; Phase 0 Step 1 verifies it).
- The SubagentStart hook is an `mcp_tool` hook served by the conexus MCP
  server (`conexus/hooks/hooks.json`), so its code ships with the `conexus`
  PyPI package. Agent definitions and the plugin copy of `_audience.py`
  (`conexus/hooks/scripts/_audience.py`, byte-identical to the package copy,
  research 14) ship with the plugin. A change that needs both lands in a
  conexus release that carries both.
- Project settings are read by `_audience.py`: the `SETTINGS` table,
  `project_text` and `provenance_label` (research 4).
- One agent in this repository already uses the key:
  `prose-edit/agents/line-editor.md` (research 9).

## Research Findings

### Investigation

Sources: the 2026-11-29 probe (T2 `nexus/subagent-context-probe-2026-11-29`),
the eval baseline (T2 `nexus/conexus-evals-baseline-2026-11-29`), the plan
(T2 `nexus/process-fixes-plan-2026-11-29`, fix 3), the audit, the round 1
gate critique (T2 `nexus_rdr/261-gate-critique-2026-11-29-r1`), and a reading
of `conexus/agents/*.md`, `src/nexus/hooks/subagent_start.py`, both
`_audience.py` copies, `tests/plugin-audience.yaml`, the tests that read agent
files, `conexus/evals/` and its README at develop `cf57a36f81`.

#### Dependency Source Verification

| Dependency | Source Searched? | Key Findings |
| --- | --- | --- |
| Claude Code agent frontmatter (`omitClaudeMd`, `disallowedTools`) | Spike, docs | Works for a plugin agent at 2.1.332 (research 1); version floor 2.1.271 from the docs (research 7) |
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
  in the nexus directory, because the throwaway directory has neither.
  *Source: T2 `nexus_rdr/261-research-2`.*
- **✅ Verified** (source search) — Body sizes (total / under shared-protocol
  headings / the rest), bytes: code-review-expert 24,794 / 15,080 / 9,714;
  substantive-critic 27,026 / 13,066 / 13,960; deep-analyst 21,439 / 14,092 /
  7,347; codebase-deep-analyzer 19,241 / 18,641 / 600; test-validator 18,614 /
  9,287 / 9,327. The middle figure is an upper bound on what moves (Gap 2).
  Pre-flight and Post-flight are near-identical in all ten agent files.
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
- **❓ Assumed** (docs only) — `omitClaudeMd` needs Claude Code 2.1.271 or
  later, and an older client ignores the key and loads CLAUDE.md as today.
  Phase 0 Step 1 verifies it; Step 1 also says what changes if it is false.
  *Source: T2 `nexus_rdr/261-research-7`.*
- **✅ Verified** (source search) — By a grader grep, one of the 25 eval cases
  dispatches an in-scope agent: a01-review-gate-dispatch. n04 and o05 name
  test-validator only to assert it is not triggered. a01's graders read the
  parent's Agent call (the `subagent_type` and the Ship-when text), never the
  dispatched agent's hand-back, so no case can fail on a broken agent body.
  The grep is not a reading of the run data; Phase 0 Step 6 reads
  `report.json`.
  *Source: T2 `nexus_rdr/261-research-8`, `261-research-11`.*
- **✅ Verified** (source search) — Precedent: `line-editor` ships
  `omitClaudeMd: true` (nexus-qo7ie.1). The hook's byte budget test holds a
  plain seeded dispatch under 11,850 B (worktree case 13,950 B), last measured
  at 10,969 B; it drives a `general-purpose` dispatch only.
  *Source: T2 `nexus_rdr/261-research-9`.*
- **✅ Verified** (source search) — The frontmatter ships in the plugin, so it
  applies to every install; the rules file reaches only a project that names
  it. code-review-expert.md:112 tells the reviewer to check "Compliance with
  project-specific standards from CLAUDE.md files". After a plugin update the
  new agent files run against the old CLI for the rest of that session
  (version lockstep, RDR-143). With no CLI, the launcher serves a stand-in
  and the hook cannot inject (inferred, not read).
  *Source: T2 `nexus_rdr/261-research-10`.*
- **✅ Verified** (source search) — In an eval, a plugin MCP server runs only
  as a stand-in from `mocks/` (README lines 94-96); `mocks/nexus/` has stand-ins
  for `mailbox_send` and `nx_answer` only. `--mocks off` runs the real servers
  against the real store and the README forbids it on a machine with a live
  install (lines 83-84).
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
  *Source: T2 `nexus_rdr/261-research-13`.*
- **✅ Verified** (source search) — Each agent names its own Next Step target;
  the hook's storage docs are skipped for code-review and code-nav types;
  agent types appear plugin-qualified (`conexus:code-review-expert`, the hook
  payload) and bare (`code-review-expert`, a01's grader); the probe's omit
  variant removed 22,991 B for 8,410 tokens, about 2.7 bytes a token.
  *Source: T2 `nexus_rdr/261-research-14`.*

### Critical Assumptions

- [ ] In the nexus directory, `omitClaudeMd` drops at least the user's
  ~/.claude/CLAUDE.md from a plugin agent. — **Status**: Unverified (verified
  only in a throwaway directory) — **Method**: Spike (Phase 0 Step 3)
- [ ] An older Claude Code (below 2.1.271) ignores the key without error. —
  **Status**: Unverified — **Method**: Docs Only, checked in Phase 0 Step 1
  against the Claude Code changelog and, if an old client is at hand, by one
  dispatch
- [ ] An eval can put the hook's new text in front of a dispatched agent. The
  real hook cannot run in an eval (research 11), so the design records the
  hook's output in-process from each tree and serves it as a stand-in for
  `hook_subagent_start` in the eval's mocks. Unverified: that the runner
  serves a stand-in for that tool to an `mcp_tool` SubagentStart hook, and
  whether a stand-in can be scoped to the agent-outcome cases so the 25-case
  run keeps the baseline's conditions. — **Status**: Unverified — **Method**:
  Spike (Phase 0 Step 5)
- [ ] An eval grader can read a dispatched agent's hand-back (the Agent tool
  result in the parent's transcript). — **Status**: Unverified — **Method**:
  Spike (Phase 0 Step 5)
- [ ] The rules a reviewer applies fit in 8 KB. — **Status**: Verified for
  the draft in Appendix A — **Method**: Source Search

## Proposed Solution

### Approach

1. **`omitClaudeMd: true` on the five read-only agents**: code-review-expert,
   substantive-critic, deep-analyst, codebase-deep-analyzer and
   test-validator. The code-writing agents (developer, debugger,
   architect-planner, strategic-planner, deep-research-synthesizer) keep
   CLAUDE.md: they run the work CLAUDE.md is written for.
2. **A project-named rules file, injected by the SubagentStart hook** into
   those five agent types. nexus names `.nexus/subagent-rules.md` in
   `.nexus/project.json` under a new key, `subagent_rules`. The file copies the
   rules a reviewer applies from AGENTS.md, from ~/.claude/CLAUDE.md and (if
   Phase 0 needs it) from MEMORY.md; each rule names its source.
3. **A fallback for every other project (Sam's rulings, research 15 and
   16)**: when the key is unset, the hook injects into the same five agent
   types the project's own CLAUDE.md and AGENTS.md, read from the checkout's
   root, and the user's own ~/.claude/CLAUDE.md. A project with no setting
   gives its reviewers the instruction text they get today, as AGENTS.md
   line 83 requires of a plugin behaviour change. For those projects the hook
   injects the same bytes the harness dropped, so their saving on instruction
   files is zero, and their only saving is the body cuts. Only nexus, or
   another project that sets `subagent_rules`, saves on instruction files.
4. **Agent bodies cut to 8,192 bytes or less**, all ten agents, by moving the
   protocol text that is truly shared into one block the hook injects and
   keeping the role text and the agent-specific protocol in each body.

### Technical Design

**The setting.** One new row in `_audience.SETTINGS`, in both copies (the
plugin's `conexus/hooks/scripts/_audience.py` and the package's
`src/nexus/hooks/_audience.py`, which a test keeps identical):
`Setting("subagent_rules", "line", None, True, False, "project only", None, 200)`.
The value is a path relative to the repository root. The reader refuses an
absolute path, a path with `..`, and a path whose resolved target is outside
the repository, and reports each as a settings problem, which
`nx settings check` already prints. Project only: the rules belong to the
repository the reviewer is reviewing.

**Which repository.** The hook resolves the path against the dispatch's own
checkout (the payload `cwd`'s top level), not `_repo_root`, which follows
`--git-common-dir` to the main checkout. A reviewer dispatched into a linked
worktree then reads the rules file of the branch it reviews.

**Which agent types.** `_OMIT_CLAUDE_MD_TYPES` holds the five bare names. The
hook strips a leading `conexus:` from the payload's `agent_type` and compares
the result exactly, so both spellings in use (research 14) match and a
substring such as `code-review` in another type's name does not. The hook
cannot read the agent files, because the MCP server's `CLAUDE_PLUGIN_ROOT` is
not expanded (the module docstring records why), so the set is a constant
beside the frontmatter it mirrors; the Test Plan holds the two together.

**The injection.** `subagent_start.run()` gains one section, after the
Orchestration table:

```text
// Illustrative; verify helper names against _audience during implementation
if _bare(agent_type) in _OMIT_CLAUDE_MD_TYPES:
    path = _project_text(data, "subagent_rules")
    parts.append(_subagent_rules_section(checkout, path) if path
                 else _instruction_files_section(checkout, account_home))
```

`_subagent_rules_section` returns the file's text after its provenance label
(`provenance_label`, RDR-259 Decision 2). A missing or unreadable file gives
one line naming the path and the reason. A file over 8,192 bytes is not
injected; the line says how large it is. `_instruction_files_section`
(Sam's rulings) injects, in this order, the checkout's `CLAUDE.md`, its
`AGENTS.md`, and the user's `CLAUDE.md`, each after a line naming it. The
user's file is `.claude/CLAUDE.md` under the account home that `_audience`
already resolves (its `_ACCOUNT_HOME_OVERRIDE` seam is how tests move it), or
`$CLAUDE_CONFIG_DIR/CLAUDE.md` when that variable is set (where Claude Code
reads it from is inferred, not read; Phase 0 Step 4 checks it). Files that
resolve to the same path, as nexus's CLAUDE.md symlink to AGENTS.md does, are
injected once. A missing file is skipped without a line. The section stops
at 65,536 bytes in all and says so; the order puts the project's files, the
ones a diff is checked against, ahead of the user's. In nexus's shape the
three files are 47.7 KB (AGENTS.md 25.8 KB once, ~/.claude/CLAUDE.md 21.9 KB,
research 6), under the cap; the cap is reached only by a project whose
CLAUDE.md and AGENTS.md are separate and large. It does not expand a
CLAUDE.md's `@` imports, which Claude Code does (a known gap, Risks). Every
other agent type gets neither section.

**The protocol block.** A new constant, `_AGENT_PROTOCOL`, about 1.5 KB,
injected for every `conexus:` agent type. It carries only text that is the
same in every body today: read the T1, T2 and T3 tiers before work, validate
the relay's required fields and use the RECOVER steps when one is missing,
write findings back before returning, and skip the nexus tool steps when the
tools are absent. It does not carry the Next Step instruction: each agent's
target and condition differ (research 14), so each body keeps its own. It
replaces `_RELAY` for `conexus:` types, whose relay table it contains; every
other block, including the storage docs that `_classify` skips for
code-review and code-nav types, is sent exactly as today. The on-disk
references (`conexus/resources/agent-shared/CONTEXT_PROTOCOL.md`,
`RELAY_TEMPLATE.md`) stay as the long form the block points to.

The shared text goes into the hook, not into a file each agent reads,
because the hook's text is always in the first turn and a file is read only
when the agent chooses to read it. The audit is the evidence on choosing: 30
of 40 conexus skills had no call in 19 days.

**The bodies.** Each body keeps:

- its frontmatter, its role (what it checks, how it reasons), its Ship-when
  rounds text and its mandatory output blocks (code-review-expert's Test
  Falsifiability and Verdict; substantive-critic's Critique Summary and
  Verdict; test-validator's FALSIFICATION and report);
- its own Next Step target and condition;
- in code-review-expert, substantive-critic and developer, the gate-record
  paragraph (`procedure_run(name="gate_record", ...)`, the four fields
  written unchanged, never composing the tag string) and, in the two
  reviewers with `memory: user`, the paragraph that keeps agent memory from
  standing in for the T2 gate record; in substantive-critic, the Completion
  Protocol line that the gate record is mandatory and its checklist line.
  These stay in the bodies, not the protocol block, because they belong to
  three of the ten agents and the bounding paragraph is safe only beside the
  `memory: user` line in the same file. `tests/test_gate_record_tags_lint.py`
  stays as it is and stays green;
- a short Relay Reception section (the five-item checklist and the RECOVER
  pointer) and a short Context Protocol section (its `CONTEXT_PROTOCOL.md`
  reference and the Agent-Specific PRODUCE list), which
  `test_plugin_structure.py` and `test_relay_bead_field_wording.py` require
  and which carry the agent-specific storage targets.

The rest of the shared-heading text goes. substantive-critic's role text
(13,960 B, three Verdict blocks) and, to a lesser degree, code-review-expert's
(9,714 B) and test-validator's (9,327 B) also need cuts. Those cuts merge
repeated blocks and drop prose that restates a rule the output template
already enforces. They do not drop a check.

**Audience declarations.** `tests/plugin-audience.yaml` gains the setting
(header list and a `SETTING:subagent_rules` entry for the rules section), an
`EVERY-USER` entry with gate `data` for the instruction-files section, an
`EVERY-USER` entry for `_AGENT_PROTOCOL`, and the module's predicate list
gains any reader the sections call. `docs/settings.md` gains the row, printed
by `uv run python -m tests._settings_doc`.

**What the trim saves.** Measured values are in Research Findings; the
expectation is in Validation, Performance Expectations.

### Existing Infrastructure Audit

| Proposed Component | Existing Module | Decision |
| --- | --- | --- |
| `subagent_rules` setting | `_audience.py` `SETTINGS`, plugin and package copies | Extend both: one row, same reader and problem reporting |
| Rules injection and fallback | `src/nexus/hooks/subagent_start.py` | Extend: two sections; provenance label as for `preflight` |
| Protocol block | `_RELAY` in the same module | Replace for `conexus:` types; unchanged for others |
| Long-form protocol | `conexus/resources/agent-shared/` | Reuse as the reference the block names |
| Gate-record and memory text | the three writer bodies | Keep in place; its lint unchanged |
| Audience entries | `tests/plugin-audience.yaml` | Extend |
| Hook stand-in for evals | `conexus/evals/mocks/` | Extend, as Phase 0 Step 5 finds possible |

### Decision Rationale

`omitClaudeMd` is the only switch that removes CLAUDE.md from a subagent; the
hook can add text but cannot remove any (research 4). A rules file named by
the project keeps nexus's rules out of plugin text, as RDR-259 requires, and
lets any project do the same. The instruction-files fallback (Sam's
rulings) makes the change opt-in for every other project, which is what AGENTS.md line 83 asks of a
plugin behaviour change. Putting the shared protocol in the hook replaces up
to ten copies with one and uses a channel that is already in every first turn.

## Alternatives Considered

### Alternative 1: Trim only the hook and the bodies, keep CLAUDE.md

**Description**: Cut the bodies and the hook; leave instruction files alone.

**Pros**: No rules file, no copy of Sam's rules, nothing depends on a client
version, nothing changes for plugin users' instruction files.

**Cons**: The hook is about 5% of the first turn (research 6). The instruction
files are the largest block a subagent receives, and this leaves them in place.

**Reason for rejection**: It leaves Gap 1 open. Sam ruled for `omitClaudeMd`
(item 7).

### Alternative 2: Shared protocol in one file each agent reads

**Description**: Bodies say "read `agent-shared/PROTOCOL.md` first".

**Pros**: Plugin-only change; no PyPI release; the text ships with the bodies.

**Cons**: It costs each agent a tool call, and an agent that skips the read
works without the protocol. The audit shows on-demand guidance mostly goes
unread.

**Reason for rejection**: It is less reliable than the hook, and nothing
enforces the read. If Phase 1 is delayed, it is the fallback (Failure Modes).

### Alternative 3: `omitClaudeMd` on every conexus agent

**Description**: Developers and debuggers drop CLAUDE.md too, and the rules
file grows to cover them.

**Pros**: Larger saving per run (developer was dispatched 327 times in the
audit's after window).

**Cons**: The code-writing agents use most of CLAUDE.md: the push procedure,
worktree rules, test-running rules and lab hosts. A rules file holding all of
that is CLAUDE.md under another name.

**Reason for rejection**: Outside Sam's ruling (item 7 names the five).

### Briefly Rejected

- **Disallow Skill on reviewers as part of this RDR**: not in Sam's rulings;
  it is an option for Sam at accept.
- **A user-level rules key (`~/.config/nexus/conexus.json`)**: Sam's
  personal rules would then come from his own file and not a copy. Rejected
  for now: the brief names a project file, and a user key adds a second
  merge rule to RDR-259's table. A later RDR can add it.
- **A lint tying `_OMIT_CLAUDE_MD_TYPES` to the frontmatter**: that is a new
  accounting check (RDR-258 rule (h)). The behaviour tests in the Test Plan
  drive the hook with literal type strings and with each shipped agent that
  sets the key, which catches the same drift.

## Trade-offs

### Consequences

- Positive: each read-only dispatch in nexus loses about 50 KB of instruction
  text and part of the repeated protocol; the exact figure depends on the
  Phase 0 outcome.
- Positive: the shared protocol has one home, so a protocol change is one
  edit.
- Negative: Sam's personal rules now exist in two places, his file and the
  rules file. The copy names each source, so a stale rule can be traced, but
  nothing keeps the copy current.
- Negative: the change spans the plugin and the PyPI package, so it waits for
  a conexus release (Sam's).
- Neutral for every project with no setting: the hook carries the project's
  CLAUDE.md and AGENTS.md and the user's CLAUDE.md instead of the harness, so
  those projects lose nothing and save nothing on instruction files. Their
  only saving is the body cuts. Only nexus, or a project that sets
  `subagent_rules`, saves on instruction files.
- Negative for those projects: the hook's copy has no `@` imports, and a
  project whose CLAUDE.md and AGENTS.md together pass the cap loses the
  user's file first.

### Risks and Mitigations

- **Risk**: a reviewer stops applying a rule it applied before, because the
  rule was in CLAUDE.md and not in the rules file.
  **Mitigation**: Appendix B dispositions every rule of AGENTS.md,
  `.claude/rules/`, `~/.claude/rules/` and ~/.claude/CLAUDE.md, and Appendix A
  carries the ones a reviewer applies. The agent-outcome cases and the three
  post-release transcripts are read for it. The rollback is a frontmatter
  line per agent and a plugin release.
- **Risk**: the frontmatter ships before the hook, and reviewers run with
  neither CLAUDE.md nor the rules.
  **Mitigation**: Activation Step 1's order. The frontmatter commit does not
  land on develop until the hook commit is on develop and in the same release
  candidate.
- **Risk**: the plugin's new agent files run against an older `nx` (the
  first session after a plugin update, per RDR-143's lockstep, or an install
  whose CLI was not upgraded). Reviewers then have neither CLAUDE.md nor the
  rules file nor the fallback, and every agent lacks the protocol block.
  **Mitigation**: plugin and package ship together in a conexus release, and
  the lockstep upgrade takes effect at the next session. The window is one
  session per update; it is listed under Failure Modes.
- **Risk**: a Claude Code client older than 2.1.271 rejects the unknown key.
  **Mitigation**: Phase 0 Step 1 checks this before any code.
- **Risk**: body cuts change an agent's output in a way the 25-case suite
  cannot see, because no case grades a dispatched agent's hand-back
  (research 8).
  **Mitigation**: the five agent-outcome cases, run before and after
  (Validation), and the transcript reading in Activation Step 3.
- **Risk**: a project CLAUDE.md that uses `@` imports loses the imported
  text in the five agents.
  **Mitigation**: the fallback line names the file and says imports are not
  expanded; a project that relies on imports sets `subagent_rules`.

### Failure Modes

- Rules file missing or over the cap: the injected line says so, the reviewer
  works without it, and `nx settings check` reports the problem. Visible in
  the transcript.
- Path outside the repository: refused as a settings problem; nothing injected.
- `omitClaudeMd` ignored (old client): today's behaviour plus the rules file.
- Silent cases, where the hook adds nothing and the agent does not know:
  - the CLI is not installed or cannot start, and the launcher serves its
    stand-in (research 10);
  - the hook times out or raises;
  - the first session after a plugin update, while the old CLI is still
    running (RDR-143);
  - the hook's `_audience` import fails and `project_text` falls back to
    `None` (the module's existing fallback): the instruction-files
    section still runs, because with no setting read it is the branch taken.
  In each, the five agents run with neither CLAUDE.md nor the rules. This is
  the exposure the frontmatter adds, and it is why rollback of the frontmatter
  half is a plugin release (Day 2 Operations).

## Implementation Plan

### Prerequisites

- [ ] Sam accepts this RDR; the epic and one
  child bead per phase are created at accept (ruling item 5).
- [ ] Phase 0 is done and its outcome is recorded.
- [ ] The 25-case before-run exists (done: research 5); the five agent-outcome
  cases' before-run exists (Phase 2 Step 1).

### Minimum Viable Validation

Two things, both in scope. First, the after-run meets the pass bar in
Validation: the 25 cases and the five agent-outcome cases, with the cut bodies,
the frontmatter and the hook's recorded output as a stand-in. Second, after
the release, three reviewer transcripts dispatched from the nexus directory
show the CLAUDE.md attachment gone, the rules file present after its label,
and a first turn below 72k tokens.

### Phase 0: Probe from the nexus directory (no repo edit)

#### Step 1: Verify the version floor

Read the Claude Code changelog for the release that added `omitClaudeMd` and
for how an older client treats an unknown agent frontmatter key; where an
older client is at hand, dispatch one agent carrying the key. If the floor is
2.1.271 and older clients ignore the key, the plan stands. If it is false:

- an older client that ignores the key but whose floor is higher than 2.1.271
  changes only the number this RDR states;
- an older client that refuses to load an agent with the key would lose the
  five agents entirely. The frontmatter half then waits until the plugin's
  supported Claude Code floor is at or above the key's floor, and the RDR
  comes back to Sam with that date. Phases 1 and 2's protocol block, body
  cuts and rules file go ahead without it.

#### Step 2: Build the variants

Copy `conexus/` to a scratchpad as before, with variants (a) as-is, (b)
`omitClaudeMd: true` and (d) `omitClaudeMd` plus Skill disallowed, on
code-review-expert.

#### Step 3: Dispatch from the nexus directory

From a nexus linked worktree, run one read-only dispatch per variant (the
probe's `claude -p` command, with the worktree as the working directory) on a
file under `tests/`, so a nested `tests/CLAUDE.md` load and a path-scoped
`.claude/rules/` file can show up. Repeat (a) and (b) once from the primary
checkout's path, read-only, because the auto memory path is keyed to the
directory.

#### Step 4: Record what arrives

For each run, record from the subagent transcript: which instruction files
arrive (user CLAUDE.md, AGENTS.md, AutoMem, `.claude/rules/*`,
`~/.claude/rules/*`, nested `tests/CLAUDE.md` after a read), the skill
listing, and the first-turn tokens. Also record which path the user's
CLAUDE.md came from, and repeat variant (a) once with `CLAUDE_CONFIG_DIR`
pointing at a scratch directory, so the fallback reads the user's file from
the same place Claude Code does.

#### Step 5: Prove the eval path

Check, on one dry case, that a stand-in for `hook_subagent_start` reaches a
dispatched agent through the SubagentStart `mcp_tool` hook, whether a
stand-in can be scoped to some cases (case-level mocks or a second suite root
with its own `mocks/`), and that a grader can read the dispatched agent's
hand-back. If the stand-in cannot reach the agent, the agent-outcome cases
carry the protocol block and rules text in their fixture instead, and the
hook half is tested only by the unit tests and Activation Step 3.

#### Step 6: Read the baseline run data

Read the baseline's `report.json` and list the cases that dispatched an
in-scope agent, to replace research 8's grader grep.

Phase 0 is done when a table per variant is in T2 and one outcome below is
chosen. The outcomes, and what each does to the plan:

- **O1. All instruction files drop** (user CLAUDE.md, AGENTS.md, AutoMem):
  the rules file carries Appendix A sections A to D. Expected saving is the
  full 54-55 KB.
- **O2. CLAUDE.md files drop, AutoMem stays**: section C goes from the rules
  file (MEMORY.md still arrives); the saving is about 48 KB.
- **O3. Only the user's CLAUDE.md drops; AGENTS.md stays**: section A and the
  AGENTS.md lines of section D go from the rules file; the saving is about
  22 KB.
- **O4. Nothing drops in the nexus directory**: `omitClaudeMd` delivers
  nothing here. Phases 1 and 2 keep the protocol block and the body cuts;
  the frontmatter, the rules file and the fallback are dropped, and this RDR
  goes back to draft for that half.
- **Nested and path-scoped files**: if a nested `tests/CLAUDE.md` or a
  path-scoped rule stops loading under `omitClaudeMd`, the rules file gains
  the lines Appendix B marks for that case.

### Phase 1: Code Implementation, hook and setting

Tests first, in the three RDR-259 fixtures (plain, project-strict,
user-strict). This phase touches the package (`src/nexus/hooks/`) and the
plugin's copy of `_audience.py`, so it ships in a conexus release that
carries both.

#### Step 1: The setting

`subagent_rules` row in both `_audience.py` copies; path checks and problem
reporting.

#### Step 2: The sections

`_OMIT_CLAUDE_MD_TYPES` and the bare-name match, `_subagent_rules_section`,
`_instruction_files_section`, and the section in `run()`,
resolving paths against the dispatch's checkout.

#### Step 3: The protocol block

`_AGENT_PROTOCOL` for `conexus:` types, replacing `_RELAY` for those types
only.

#### Step 4: Declarations and the rules file

Audience entries, the `docs/settings.md` row, a changelog fragment, and
nexus's `.nexus/subagent-rules.md` from Appendix A, cut to the Phase 0
outcome. `.nexus/project.json` gains the key in Activation Step 2, not here.

Review: code-review-expert and substantive-critic, then test-validator.
Native Windows before the push (AGENTS.md rule 14; `src/nexus/hooks/**` and
`conexus/hooks/**` are in the Windows set). Done when the tests are green on
macOS and Windows.

This phase is safe to ship alone: while CLAUDE.md still loads, the rules file
and the fallback only repeat what the agent already has.

### Phase 2: Code Implementation, agent bodies and frontmatter

#### Step 1: Agent-outcome cases and their before-run

Write the five agent-outcome cases (Validation) and run them three times each
on the uncut bodies, with the current hook's recorded output as the stand-in
(or in the fixture, per Phase 0 Step 5). This is their before-run.

#### Step 2: Census of the tests that read agent files

Re-run the census (research 12 lists 28 files) and, for each, say whether the
cuts break it. A test that pins a removed sentence is deleted with the
sentence; a test that pins behaviour the body keeps (the gate-record lint,
the structure test, the reception line, the verdict vocabulary,
`tests/fixtures/context-budgets.txt` baselines) is kept and stays green.

#### Step 3: Cut the bodies

Cut each of the ten bodies to 8,192 bytes or less (`wc -c`), keeping what
Technical Design lists.

#### Step 4: Add the frontmatter

`omitClaudeMd: true` on the five read-only agents.

#### Step 5: The after-run

Run the 25 cases and the five agent-outcome cases with the cut plugin copy
and the branch hook's recorded output. Compare run for run with the
before-runs.

Review: both reviewers on the cuts, with the eval results in the brief.
Done when the pass bar is met.

### Phase 3: Operational Activation

#### Activation Step 1: Release, and the order with RDR-260

A conexus release (Sam's) carrying Phase 1 and Phase 2, or Phase 1 in an
earlier release. Never Phase 2 in a plugin-only release ahead of Phase 1:
the `omitClaudeMd` frontmatter ships with the hook or after it, never before.
The plan puts RDR-260's first implementation phase (its fix 1.1) and this
RDR's body cuts in one plugin release; the recommended vehicle is one conexus
release carrying RDR-260 phase 1.1 and this RDR's Phases 1 and 2. Neither RDR
waits for the other: if one is ready first, it ships without the other. The
frontmatter key needs Claude Code 2.1.271 or later (Phase 0 Step 1 settles
what an older client does).

#### Activation Step 2: Set the key

After the release is installed, set `subagent_rules` in nexus's
`.nexus/project.json` (one commit, no release). An older reader would report
the key as unknown, which is why it waits for the install. Between the
install and this commit the instruction-files fallback covers nexus's
reviewers with AGENTS.md (through the CLAUDE.md symlink) and the user's
CLAUDE.md.

#### Activation Step 3: Read three transcripts

Read three reviewer transcripts dispatched from the nexus directory: the
CLAUDE.md attachment absent (or as the Phase 0 outcome says), the rules file
present after its label, the hand-back carrying its mandatory blocks and a
T2 gate record where the brief asked for one, and the first turn below 72k
tokens. Done when the three are recorded in T2.

### Day 2 Operations

| Resource | List | Info | Delete | Verify | Backup |
| --- | --- | --- | --- | --- | --- |
| `.nexus/subagent-rules.md` | N/A (one tracked file) | `nx settings check` names the file and its size | Remove the key, then the file | `nx settings check`; a reviewer transcript | git |
| `subagent_rules` key | `nx settings check` | Same | Edit `project.json` | Same | git |

Rollback, by half:

- **Frontmatter half** (`omitClaudeMd`): delete one frontmatter line per agent
  and ship a plugin release. This is the only rollback that gives the five
  agents CLAUDE.md back, so it is a release, not a commit.
- **Rules file**: remove the `subagent_rules` key; one commit, no release,
  effective at the next dispatch. The instruction-files fallback then
  injects AGENTS.md and the user's CLAUDE.md, so this is safe alone.
- **Body cuts and protocol block**: revert the commits; conexus release.

### New Dependencies

None.

## Test Plan

- **Scenario**: project-strict repo whose `project.json` names a rules file;
  hook payload `agent_type: conexus:code-review-expert`. — **Verify**: the
  output holds the file's text after its provenance label.
- **Scenario**: the same payload dispatched into a linked worktree whose
  branch has a different rules file from the main checkout. — **Verify**: the
  worktree's file is injected.
- **Scenario** (Sam's rulings): a plain repo with no setting, whose CLAUDE.md
  and AGENTS.md each carry a distinct marker line, and a test account (set
  through the `_ACCOUNT_HOME_OVERRIDE` fixture seam, never `HOME`, per
  tests/AGENTS.md) whose `.claude/CLAUDE.md` carries a third; payload
  `agent_type: conexus:code-review-expert`. — **Verify**: no rules section;
  the output carries all three markers, each after its file's naming line,
  project files before the user's. The same with `conexus:developer`: no
  marker (that agent keeps the harness's CLAUDE.md).
- **Scenario**: the same, with `CLAUDE_CONFIG_DIR` set (by `monkeypatch`) to
  a temporary directory whose `CLAUDE.md` carries a fourth marker. —
  **Verify**: the fourth marker reaches the reviewer and the account-home
  file's marker does not.
- **Scenario**: a repo with a rules file set and the same test account. —
  **Verify**: the rules section only; none of the three markers.
- **Scenario**: a repo whose CLAUDE.md is a symlink to AGENTS.md (nexus's
  shape) and no setting. — **Verify**: the text appears once.
- **Scenario**: a repo with only AGENTS.md, and one with neither. —
  **Verify**: the first injects AGENTS.md; the second injects nothing and no
  error line.
- **Scenario**: project files over 65,536 bytes together, with the test
  account's file present. — **Verify**: the text stops at the cap and the
  line says so; the user's marker is the part left out.
- **Scenario**: key set, file missing. — **Verify**: one line naming the path
  and "missing"; no traceback.
- **Scenario**: file over 8,192 bytes. — **Verify**: not injected; the line
  gives the size.
- **Scenario**: value `../outside.md`, an absolute path, and a symlink out of
  the repo. — **Verify**: each refused; `nx settings check` reports it.
- **Scenario**: a literal table of type strings written in the test, not read
  from `_OMIT_CLAUDE_MD_TYPES`: the five names in both spellings
  (`conexus:code-review-expert` and `code-review-expert`), plus
  `conexus:developer`, `general-purpose` and `my-code-review-helper`. —
  **Verify**: the ten in-scope strings get the rules section; the three others
  get none.
- **Scenario**: for each agent file under `conexus/agents/` whose frontmatter
  sets `omitClaudeMd: true`, the hook with that agent's plugin-qualified type
  and the key set. — **Verify**: the rules section is present, and the number
  of such files is at least five (a run that found none fails).
- **Scenario**: a `conexus:` dispatch and a non-conexus dispatch. —
  **Verify**: the first gets `_AGENT_PROTOCOL` and not `_RELAY`; the second
  gets `_RELAY` as today; a `conexus:code-review-expert` dispatch still skips
  the storage docs as `_classify` decides today.
- **Scenario**: the byte budget test, with one added case: a
  `conexus:code-review-expert` dispatch in a project whose rules file is at
  the 8,192-byte cap. — **Verify**: the hook's output less the rules section
  stays under the existing 11,850-byte budget, and the rules section is under
  its cap. The case adds no new number. The existing `general-purpose` cases
  pass unchanged.
- **Scenario**: the gate-record lint, the structure test and the reception
  line test after the cuts. — **Verify**: green, with their pins unchanged.
- **Scenario**: the eval after-run. — **Verify**: the pass bar below.

## Validation

### Testing Strategy

Two parts, both run before and after the cuts with the same command (research
5's, same flags, same `-j 4`, new output paths).

**The 25-case suite (Sam's item 8).** It validates routing and descriptions:
which agent or skill the main session reaches for, and how it briefs it. By
research 8 and 11, no case reads what a dispatched agent hands back, so it
cannot fail on a broken agent body.

**Five agent-outcome cases (added, required).** One per in-scope agent, each
dispatching that agent on a seeded fixture and grading the agent's own
hand-back:

| Case | Seeded fixture | Graded in the hand-back |
| --- | --- | --- |
| code-review-expert | a function whose name and body disagree, and a test that cannot fail | the Verdict block with its fields, a blocker count of at least one, the seeded defect named, the Test Falsifiability section naming the test |
| substantive-critic | a spec and code that drift on one stated rule | the Critique Summary and Verdict block, `critical_count` of at least one, the drift named |
| test-validator | a test file where one test cannot fail | the FALSIFICATION section naming that test |
| deep-analyst | a two-module failure whose cause is in the module the symptom does not name | the cause named with the evidence line |
| codebase-deep-analyzer | a small package with one import cycle | the cycle named |

They are additional to Sam's item 8, and required, because they are the only
part that can fail when a body cut breaks an agent. Adding them changes
pre-declared test criteria, so Sam confirms them at accept (item 3).

Pass bar, stated before any after-run:

1. Each agent-outcome case passes at least 2 of 3 after, and no fewer runs
   than it passed before. A mandatory-block grader that passed 3 of 3 before
   passes 3 of 3 after.
2. a01-review-gate-dispatch passes 3 of 3.
3. The 25 cases' overall score is 0.93 or higher (baseline 0.968).
4. No case of the 25 that scored 1.00 in the baseline passes fewer than 2
   of 3.
5. A case that drops two runs or more against its before-run is run again
   (three more runs) and judged on all six. A case still down is a blocker:
   fix the cut or restore the text, then rerun the case.

The four cases below 3 of 3 in the 25-case baseline are compared, not gated:
they did not pass in the baseline either.

### Performance Expectations

The planner expected a reviewer's first turn in the nexus directory to fall
from about 81k tokens. At about 2.7 bytes a token (research 14): under outcome
O1 about 55 KB of instruction text goes, and the body cut removes 10 to 19 KB
a reviewer (from 18.6-27.0 KB to at most 8 KB); the rules file (Appendix A,
about 6 KB) and the protocol block (about 1.5 KB) come back. Net, roughly 58
to 66 KB, or 21k to 24k tokens fewer, which puts the first turn near 56k to
62k. Activation Step 3's check is "below 72k": above that, the trim did not
land, and the Phase 0 table is where to look first.

## Finalization Gate

### Contradiction Check

The audit's preamble figure (84 KB, about 21k tokens) disagrees with the
re-measure (78-83k tokens, research 6); this RDR uses the re-measure. The
sub-agents doc says auto memory is not loaded into subagents; the transcripts
show it is (research 2); Phase 0 settles what `omitClaudeMd` does to it. The
plan's fix 3.2 said "the eval subset passes before and after"; Sam's item 8
named the full 25-case suite, and this RDR runs it, adding five agent-outcome
cases because the 25 cannot fail on a broken body (research 8, 11); Sam
confirms the addition (item 3). The plan named Skill removal for reviewers;
it is not in Sam's rulings, so it is an option, not a decision. Sam's item 7
put the rules file in "nexus names" terms and did not settle plugin users
outside nexus; his later rulings (research 15 and 16) did, and the design
follows them. The draft's claim that "a project with no key sees only the
protocol block change" was false (round 1 critique, C1); the
instruction-files fallback replaces it. No other contradiction
found between the research, the
rulings and the design.

### Assumption Verification

Five critical assumptions are listed. One is verified (the rules fit in 8 KB).
Four are verified in Phase 0 before any code: the nexus-directory behaviour of
`omitClaudeMd` (Step 3, with a planned branch for each outcome), the
old-client behaviour (Step 1, with what changes if it is false), the hook
stand-in in an eval (Step 5, with a fallback to fixture text), and a grader
reading a hand-back (Step 5). The plugin-agent behaviour in a plain directory
is verified by spike (research 1).

#### API Verification

| API Call | Library | Verification |
| --- | --- | --- |
| `omitClaudeMd: true` in plugin agent frontmatter | Claude Code 2.1.332 | Spike (research 1); precedent `line-editor` (research 9) |
| `disallowedTools: [Skill]` drops the skill listing | Claude Code 2.1.332 | Spike (research 1) |
| `omitClaudeMd` version floor 2.1.271 and old-client behaviour | Claude Code | Docs Only (research 7); Phase 0 Step 1 |
| Eval stand-in for an `mcp_tool` hook; grader reading a hand-back | `claude plugin eval` | Unverified; Phase 0 Step 5 (README, research 11) |
| `_audience.Setting`, `project_text`, `provenance_label` | nexus | Source Search (research 4, 14) |
| SubagentStart `additionalContext` | Claude Code | In use today (`subagent_start.run`) |

### Scope Verification

The Minimum Viable Validation is in scope: the eval after-run (the 25 cases
and the five agent-outcome cases) is Phase 2's exit, and the three
transcripts are Activation Step 3's exit. Neither is deferred.

### Cross-Cutting Concerns

- **Versioning**: the frontmatter key needs Claude Code 2.1.271 or later;
  Phase 0 Step 1 settles what an older client does. Plugin and package ship
  together (Activation Step 1); the first session after an update runs the
  new agents against the old CLI (RDR-143, Failure Modes).
- **Build tool compatibility**: N/A.
- **Licensing**: N/A.
- **Deployment model**: a conexus release (Sam) for the hook, both
  `_audience.py` copies and the agent files; the nexus key is a commit after
  that release is installed.
- **IDE compatibility**: N/A.
- **Incremental adoption**: a project with no key sees the protocol block
  and body changes and, in the five agents, its CLAUDE.md and AGENTS.md
  carried by the hook instead of the harness (without `@` imports); it saves
  nothing on project files. Phase 1 is safe alone.
- **Secret/credential lifecycle**: N/A. The rules file is tracked text; the
  path check stops it from reading a file outside the repository. The
  instruction-files fallback reads the files Claude Code would have read, as
  the same user.
- **Memory management**: N/A (rules file at most 8 KB; instruction files
  at most 64 KiB, 47.7 KB in nexus's shape).

### Proportionality

The change is a setting, three hook sections and ten agent files, with a
probe and two eval runs around them. The document is long for that because
of Phase 0's outcomes and the two appendices, which are
the rules file's first draft and the rule walk behind it. Both appendices
could move to the rules file and a companion note once Phase 1 creates the
file.

## For Sam at accept

1. **The skill listing (not in your rulings).** The listing is 34,958 B in
   the probe. Disallowing the Skill tool removes it: code-review-expert's
   first turn went from 55,859 to 46,611 tokens (about 9k), and with
   `omitClaudeMd` as well, from 47,449 to 36,606. The cost: those agents can
   no longer load a skill. Options: (a) leave Skill on all five; (b) disallow
   it on the two reviewers only; (c) disallow it on all five. Each is one
   frontmatter line per agent and reversible. Phase 0 gives the
   nexus-directory numbers.
2. **The eval pass bar.** The five conditions under Validation, stated before
   any after-run. Changing them after a run is your call.
3. **Five agent-outcome cases, added to item 8's 25.** Your item 8 named the
   25 cases. The 25 test routing and briefing only: no case reads what a
   dispatched agent returns, so a cut that breaks an agent's body passes all
   of them. The five cases (Validation) grade each in-scope agent's own
   hand-back, before and after. This RDR makes them required; confirm the
   addition, since it changes pre-declared test criteria.
4. **The release vehicle.** Recommended: one conexus release carrying RDR-260
   phase 1.1 and this RDR's Phases 1 and 2. Alternative: Phase 1 first, and
   Phase 2 after it. Never the frontmatter ahead of the hook.
5. **Beads.** Per item 5, the epic and one bead per phase (0 to 3) are created
   at accept.

## Out of Scope

- Removing or trimming skills, the deferred-tool list or the harness prompt.
- A user-level rules key.
- Trimming AGENTS.md or ~/.claude/CLAUDE.md themselves.
- Code-writing agents' CLAUDE.md.
- Expanding `@` imports in the instruction-files fallback.

## References

- T2 `nexus/sam-ruling-process-fixes-2026-11-29` (items 5, 7, 8)
- T2 `nexus/process-fixes-plan-2026-11-29` (fix 3)
- T2 `nexus/subagent-context-probe-2026-11-29`
- T2 `nexus/conexus-evals-baseline-2026-11-29`
- T2 `nexus/process-effectiveness-audit-2026-11-29`
- T2 `nexus/sam-ruling-rdr260-261-triggers-and-omit-2026-11-29` (item 4)
- T2 `nexus/sam-ruling-rdr261-c1-user-file-2026-11-29`
- T2 `nexus_rdr/261-gate-critique-2026-11-29-r1`
- T2 `nexus_rdr/261-research-1` to `261-research-16`
- `src/nexus/hooks/subagent_start.py`, `src/nexus/hooks/_audience.py`,
  `conexus/hooks/scripts/_audience.py`, `conexus/hooks/scripts/version_lockstep_action.py`,
  `conexus/launch/nx_launch.py`
- `tests/plugin-audience.yaml`, `tests/hooks/test_subagent_start_byte_budget.py`,
  `tests/test_gate_record_tags_lint.py`, `tests/test_plugin_structure.py`,
  `tests/test_relay_bead_field_wording.py`, `tests/_audience_rules.py`
- `conexus/agents/*.md`, `conexus/resources/agent-shared/`, `conexus/evals/`
  and its README
- `prose-edit/agents/line-editor.md` (precedent)
- RDR-143, RDR-258, RDR-259, RDR-260

## Appendix A: first draft of `.nexus/subagent-rules.md`

The file the hook injects into the five read-only agents in nexus. Each rule
names its source by the rule's own lead-in (line numbers drift) and, for
finding it, the line at develop `cf57a36f81` or in ~/.claude/CLAUDE.md as
read on 2026-11-29. ~/.claude/CLAUDE.md is Sam's file; this copies from it
and does not replace it. Phase 0's outcome decides which sections ship: O1
all four; O2 A, B and D; O3 B and the ~/.claude/CLAUDE.md lines of D.
Appendix B is the walk that chose these rules.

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

- A full or parallel pytest run on the laptop goes through lab-remote (`lab-remote -- uv run pytest ...`, as a background command with output to a file); never `-n auto` locally. On chas or qwent, heavy commands go through `lab-run -c <class> -- <command>`. (~/.claude/CLAUDE.md:113-133)
- Hand runs are targeted: the changed modules' tests, by path, -k or -m. Never a second full run of a tree that already has a green one. (AGENTS.md:123)
- One full suite per box at a time; a second substrate run queues behind the suite lease. (AGENTS.md:114)
- A new worktree runs scripts/build-gate-jar.sh before its first substrate-backed test. (AGENTS.md:115)
- Never stop processes by pattern (no pkill -f, pkill -u, killall, kill $(pgrep ...)); stop only a pid you started and checked. (AGENTS.md:103)
- A diff in the Windows set is tested on native Windows before its push (uv run scripts/windows_hand_test.py --check). (AGENTS.md:124)
- Test commands: uv run pytest -n auto (unit), -m lint (meta-tests), -m integration (needs .env), and scripts/select_affected_tests.py for the tests a diff affects. (AGENTS.md:11-27)
```

Section B repeats nothing that section A states; rules both files state (composition, constructor injection, type annotations, structured logging, raw SQL, deterministic tests, integration over mocks, port 0, AI attribution) are listed once, in section A. Under outcome O3, section A is dropped because AGENTS.md still arrives, and nothing needs to move.

## Appendix B: the rule walk

Every rule of AGENTS.md, `.claude/rules/`, `~/.claude/rules/` and
~/.claude/CLAUDE.md, by block (research 13), with its disposition: **in-file**
(Appendix A carries it), **not-needed** (with the reason), or **elsewhere**
(where the agent gets it). A path-scoped rule file loads when the agent reads
a matching file; whether it still does under `omitClaudeMd` is Phase 0 Step
4's question, and if it does not, the rows marked "elsewhere, path-scoped"
gain a one-line pointer in the rules file.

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
| AGENTS.md:114, 115, 123, 124 | Worktree rules 5, 6, 13, 14 | in-file (D) |
| AGENTS.md:128-136 | Task tracking, board, settings | not-needed: session bookkeeping |
| `.claude/rules/adding-a-cli-command.md` | CLI command steps | elsewhere, path-scoped |
| `.claude/rules/ci-and-runners.md` | CI cost, runners, fork PRs | elsewhere, path-scoped |
| `.claude/rules/ci-wait.md` | CI board wait | not-needed: session workflow |
| `.claude/rules/external-service-limits.md` | QUOTAS limits | elsewhere, path-scoped (loads on reading the limits or db code) |
| `.claude/rules/phase-review-gate.md` | Phase-close item walk | elsewhere, path-scoped; also the hook's phase-gate block |
| `.claude/rules/releases-and-engine.md` | Release and engine rules | not-needed: release work is Sam's and the release skill's |
| `.claude/rules/windows-tests.md` | Windows before the push | in-file (D) and path-scoped |
| `~/.claude/rules/ci-cost-discipline.md` | CI cost directives | in-file (B, pointer) and path-scoped |
| `~/.claude/rules/context7.md` | Use Context7 for library docs | elsewhere: the sn plugin's SubagentStart text |
| `~/.claude/rules/releases.md` | Release rules | not-needed: release work is Sam's |
| ~/.claude/CLAUDE.md:1-16 | Guidance precedence, standing authorization | not-needed: grants to the session, not to a read-only agent |
| ~/.claude/CLAUDE.md:17-69 | MCP tool priority, Serena | elsewhere: the sn plugin's SubagentStart text and the agents' tool lists (Serena is disallowed in all five) |
| ~/.claude/CLAUDE.md:70-86 | Communication | in-file (B, the register line for prose under review); the rest addresses Sam |
| ~/.claude/CLAUDE.md:87-94 | Memory files, board | not-needed: session bookkeeping |
| ~/.claude/CLAUDE.md:95-105 | Coding style | in-file (A and B) |
| ~/.claude/CLAUDE.md:106-112 | Testing | in-file (A and B) |
| ~/.claude/CLAUDE.md:113-134 | Lab hosts, laptop heavy work | in-file (D) |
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
- 2026-11-29: Fix round 1. Sam decided C1 (instruction-files fallback,
  `nexus/sam-ruling-rdr260-261-triggers-and-omit-2026-11-29` item 4, with
  the user's file per `nexus/sam-ruling-rdr261-c1-user-file-2026-11-29`).
