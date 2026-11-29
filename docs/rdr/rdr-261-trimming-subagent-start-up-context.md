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
related: [RDR-258, RDR-259, RDR-260]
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
`conexus/evals/`, 25 cases run by `claude plugin eval`.

## Problem Statement

Every subagent nexus dispatches starts with about 80k tokens of context, and
most of it is text the subagent's job does not use. A reviewer reads all of
Sam's personal CLAUDE.md, all of AGENTS.md, the auto memory index, a 30 KB
skill listing and a 20-27 KB agent body that is mostly protocol copied into
every other agent body. The audit counted 1,235 subagent runs in under ten
days, so this cost repeats on every review round.

### Enumerated gaps to close

#### Gap 1: Read-only agents load instruction files written for the main session

A reviewer's first turn carries ~/.claude/CLAUDE.md (21.9 KB), AGENTS.md
(25.5 KB) and MEMORY.md (5.9 KB), 54.6 to 55.1 KB in all (research 6). Most
of that text is for the session that runs the work: the threads board, push
procedure, lab hosts, release rules, the ask format. A reviewer applies a
small part of it: the coding conventions, the hot rules a diff can break, and
a few personal rules (no AI attribution, structured logging, integration over
mocks). Today there is no way to give a reviewer that part without the rest.

#### Gap 2: Agent bodies repeat the same protocol text

The five read-only agent bodies are 18.6 to 27.0 KB each. Between 9.3 and
18.6 KB of each is shared protocol (Pre-flight, Post-flight, Relay Reception,
Context Protocol, Tool Reference, Beads, Persistence, Recommended Next Step,
Relationship) that is near-identical across all ten agents (research 3). Much
of it repeats what the SubagentStart hook already injects into the same first
turn: the relay field table, the storage-tier read order and the write-back
rule (research 4). The same rule lives in up to eleven places, and each copy
drifts on its own.

#### Gap 3: The trim must not lose a rule a reviewer applies

Dropping CLAUDE.md from a reviewer drops the project rules it checks a diff
against, such as "no new SQLite" (AGENTS.md line 73, where a violation is a
Critical in review). A cut is only safe if every rule a reviewer applies
still reaches it, and if the cut is measured by behaviour, not by bytes.

## Relationship to Prior RDRs

Searched the RDR index for: subagent, context, preamble, agent body,
CLAUDE.md, SubagentStart, settings, audience.

| Prior RDR | Relationship | What it means for this one |
| --- | --- | --- |
| RDR-259 (closed) | Origin | It made `.nexus/project.json` the place a project turns on plugin behaviour, with the rule that a hook's text reaches every user unless a setting turns it on. The rules file is a new project setting in its table (`_audience.SETTINGS`), declared in `tests/plugin-audience.yaml`. Its rationale still holds and binds this design. |
| RDR-258 (accepted) | Precedent | Its rule (h): a new accounting check (ratchet, ceiling, census, text pin) lands in report mode with an owner. This RDR adds no accounting check; it is measured by the eval suite and by transcripts. |
| RDR-260 (draft, unpushed, branch `feature/git-guard-target-rule-rdr`) | Adjacent draft | The subagent git guard by resolved target. No shared code. The process-fixes plan has its fix 1.1 and this RDR's body cuts in one plugin release; the ordering is in Implementation Plan, "Release order". |
| RDR-215 | Precedent | It ported the SubagentStart hook from bash to Python (`nexus-q02nx.18`); the module docstring's "move, do not rewrite" rule governs any edit to its classification regexes. |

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

### Technical Environment

- Claude Code 2.1.332 on the laptop. `omitClaudeMd` needs 2.1.271 or later
  (research 7, documented, not tested on an older client).
- The SubagentStart hook is an `mcp_tool` hook served by the conexus MCP
  server (`conexus/hooks/hooks.json`), so its code ships with the `conexus`
  PyPI package. Agent definitions ship with the plugin. A change that needs
  both lands in a conexus release that carries both.
- Project settings are read by `src/nexus/hooks/_audience.py`: the `SETTINGS`
  table, `project_text` and `provenance_label` (research 4).
- One agent in this repository already uses the key:
  `prose-edit/agents/line-editor.md` (research 9).

## Research Findings

### Investigation

Sources: the 2026-11-29 probe (T2 `nexus/subagent-context-probe-2026-11-29`),
the eval baseline (T2 `nexus/conexus-evals-baseline-2026-11-29`), the plan
(T2 `nexus/process-fixes-plan-2026-11-29`, fix 3), the audit, and a reading of
`conexus/agents/*.md`, `src/nexus/hooks/subagent_start.py`,
`src/nexus/hooks/_audience.py`, `tests/plugin-audience.yaml`,
`tests/hooks/test_subagent_start_byte_budget.py` and `conexus/evals/` at
develop `cf57a36f81`.

#### Dependency Source Verification

| Dependency | Source Searched? | Key Findings |
| --- | --- | --- |
| Claude Code agent frontmatter (`omitClaudeMd`, `disallowedTools`) | Spike, docs | Works for a plugin agent at 2.1.332 (research 1); version floor 2.1.271 from the docs (research 7) |
| Claude Code auto memory | Transcripts | Reaches nexus-cwd subagents, against the docs (research 2) |
| `nexus.hooks._audience` | Yes | `Setting` rows: key, kind, default, project, user, combine, failure, byte limit (lines 90-119) |
| `claude plugin eval` | Spike | Baseline run and exact command recorded (research 5) |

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
- **✅ Verified** (source search) — Body sizes (total / shared protocol / the
  rest), bytes: code-review-expert 24,794 / 15,080 / 9,714;
  substantive-critic 27,026 / 13,066 / 13,960; deep-analyst 21,439 / 14,092 /
  7,347; codebase-deep-analyzer 19,241 / 18,641 / 600 (its role text sits
  under the Relay Reception heading, so the split overstates shared text
  there); test-validator 18,614 / 9,287 / 9,327. Pre-flight and Post-flight
  are near-identical in all ten agent files.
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
  *Source: T2 `nexus_rdr/261-research-7`.*
- **✅ Verified** (source search) — One of the 25 eval cases dispatches an
  in-scope agent: a01-review-gate-dispatch. No case grades what a reviewer
  hands back. n04 and o05 name test-validator only to assert it is not
  triggered.
  *Source: T2 `nexus_rdr/261-research-8`.*
- **✅ Verified** (source search) — Precedent: `line-editor` ships
  `omitClaudeMd: true` (nexus-qo7ie.1). The hook's byte budget test holds a
  plain seeded dispatch under 11,850 B (worktree case 13,950 B), last measured
  at 10,969 B.
  *Source: T2 `nexus_rdr/261-research-9`.*

### Critical Assumptions

- [ ] In the nexus directory, `omitClaudeMd` drops at least the user's
  ~/.claude/CLAUDE.md from a plugin agent. — **Status**: Unverified (verified
  only in a throwaway directory) — **Method**: Spike (Phase 0)
- [ ] An older Claude Code (below 2.1.271) ignores the key without error. —
  **Status**: Unverified — **Method**: Docs Only, checked in Phase 0 against
  the Claude Code changelog
- [ ] The after-run of the eval suite can use a branch-built `nx` without
  touching Sam's installed tool, so the hook half is in the measurement. —
  **Status**: Unverified — **Method**: Spike (Phase 0, reading
  `conexus/launch/nx_launch.py` and one dry eval case)
- [ ] The rules a reviewer applies fit in 8 KB. — **Status**: Verified for
  the draft in Appendix A (3,757 B) — **Method**: Source Search

## Proposed Solution

### Approach

Three changes, each reversible on its own:

1. **`omitClaudeMd: true` on the five read-only agents**: code-review-expert,
   substantive-critic, deep-analyst, codebase-deep-analyzer and
   test-validator. The code-writing agents (developer, debugger,
   architect-planner, strategic-planner, deep-research-synthesizer) keep
   CLAUDE.md: they run the work CLAUDE.md is written for.
2. **A project-named rules file, injected by the SubagentStart hook** into
   those five agent types only. nexus names `.nexus/subagent-rules.md` in
   `.nexus/project.json` under a new key, `subagent_rules`. The file copies the
   rules a reviewer applies from AGENTS.md, from ~/.claude/CLAUDE.md and (if
   Phase 0 needs it) from MEMORY.md; each rule cites its source file and line.
   A plugin user whose project does not set the key gets nothing extra.
3. **Agent bodies cut to 8,192 bytes or less**, all ten agents, by moving the
   shared protocol into one block the hook injects and keeping only role text
   in each body.

### Technical Design

**The setting.** One new row in `_audience.SETTINGS`:
`Setting("subagent_rules", "line", None, True, False, "project only", None, 200)`.
The value is a path relative to the repository root. The reader refuses an
absolute path, a path with `..`, and a path whose resolved target is outside
the repository, and reports each as a settings problem, which
`nx settings check` already prints. Project only: the user file has no say,
because the rules belong to the repository the reviewer is reviewing.

**The injection.** `subagent_start.run()` gains one section, after the
Orchestration table:

```text
// Illustrative; verify the helper names against _audience during implementation
if agent_type in _OMIT_CLAUDE_MD_TYPES and (path := _project_text(data, "subagent_rules")):
    parts.append(_subagent_rules_section(repo_root, path))
```

`_OMIT_CLAUDE_MD_TYPES` holds the five plugin-qualified names
(`conexus:code-review-expert` and the other four). The hook cannot read the
agent files, because the MCP server's `CLAUDE_PLUGIN_ROOT` is not expanded
(the module docstring records why), so the set is a constant beside the
frontmatter it mirrors. `_subagent_rules_section` returns the file's text
after its provenance label (`provenance_label`, RDR-259 Decision 2). A missing
or unreadable file gives one line naming the path and the reason. A file over
8,192 bytes is not injected; the line says how large it is. Every other agent
type gets nothing.

**The protocol block.** A new constant, `_AGENT_PROTOCOL`, about 1.5 KB,
injected for every `conexus:` agent type. It states once what each body now
repeats: read the T1/T2/T3 tiers before work, validate the relay, write
findings back before returning, end with a Recommended Next Step block, and
skip the nexus tool steps when the tools are absent. Where it overlaps a block
the hook already sends (`_RELAY`, `_NX_TIERS`), it replaces that block for
`conexus:` types rather than adding to it, so the plain dispatch the budget
test measures does not grow. The on-disk references
(`conexus/resources/agent-shared/CONTEXT_PROTOCOL.md`, `RELAY_TEMPLATE.md`)
stay as the long form the block points to.

The shared text goes into the hook, not into a file each agent reads,
because the hook's text is always in the first turn and a file is read only
when the agent chooses to read it. The audit is the evidence on choosing: 30
of 40 conexus skills had no call in 19 days.

**The bodies.** Each body keeps its frontmatter, its role (what it checks, how
it reasons), its mandatory output blocks (code-review-expert's Test
Falsifiability and Verdict; substantive-critic's Critique Summary and Verdict;
test-validator's FALSIFICATION and report), and its Ship-when rounds text. The
shared sections go. Some bodies also need role text cut:
substantive-critic's role text is 13,960 B and carries three Verdict blocks;
code-review-expert's is 9,714 B; test-validator's is 9,327 B. Those cuts merge
repeated blocks and drop prose that restates a rule the output template
already enforces. They do not drop a check.

**Audience declarations.** `tests/plugin-audience.yaml` gains the setting
(header list and a `SETTING:subagent_rules` entry for the new section), an
`EVERY-USER` entry for `_AGENT_PROTOCOL` (it is process, product for every
user), and the module's predicate list stays as is or gains the reader the
section calls. `docs/settings.md` gains the row, printed by
`uv run python -m tests._settings_doc`.

**What the trim saves.** Measured values are in Research Findings; the
expectation is in Validation, Performance Expectations.

### Existing Infrastructure Audit

| Proposed Component | Existing Module | Decision |
| --- | --- | --- |
| `subagent_rules` setting | `src/nexus/hooks/_audience.py` `SETTINGS` | Extend: one row, same reader and problem reporting |
| Rules injection | `src/nexus/hooks/subagent_start.py` | Extend: one section; provenance label as for `preflight` |
| Protocol block | `_RELAY`, `_NX_TIERS` in the same module | Replace for `conexus:` types; unchanged for others |
| Long-form protocol | `conexus/resources/agent-shared/` | Reuse as the reference the block names |
| Audience entries | `tests/plugin-audience.yaml` | Extend |
| Version floor | none | None added; the key degrades on an old client (Risks) |

### Decision Rationale

`omitClaudeMd` is the only switch that removes CLAUDE.md from a subagent; the
hook can add text but cannot remove any (research 4). A rules file named by
the project keeps nexus's rules out of plugin text, as RDR-259 requires, and
lets any project do the same. Putting the shared protocol in the hook
replaces eleven copies with one and uses a channel that is already in every
first turn.

## Alternatives Considered

### Alternative 1: Trim only the hook and the bodies, keep CLAUDE.md

**Description**: Cut the bodies and the hook; leave instruction files alone.

**Pros**: No rules file, no copy of Sam's rules, nothing depends on a client
version.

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
  it is an option for Sam at accept (below).
- **A user-level rules file (`~/.config/nexus/conexus.json`)**: Sam's
  personal rules would then come from his own file and not a copy. Rejected
  for now: the brief names a project file, and a user key adds a second
  merge rule to RDR-259's table. A later RDR can add it.
- **A lint tying `_OMIT_CLAUDE_MD_TYPES` to the frontmatter**: that is a new
  accounting check (RDR-258 rule (h)). The behaviour test in the Test Plan
  drives the hook with each shipped agent that sets the key and asserts the
  injection, which catches the same drift.

## Trade-offs

### Consequences

- Positive: each read-only dispatch in nexus loses about 50 KB of instruction
  text and about 14 KB of repeated protocol; the exact figure depends on the
  Phase 0 outcome.
- Positive: the protocol has one home, so a protocol change is one edit.
- Negative: Sam's personal rules now exist in two places, his file and the
  rules file. The copy cites each source line, so a stale rule can be traced,
  but nothing keeps the copy current.
- Negative: the change spans the plugin and the PyPI package, so it waits for
  a conexus release (Sam's).

### Risks and Mitigations

- **Risk**: a reviewer stops applying a rule it applied before, because the
  rule was in CLAUDE.md and not in the rules file.
  **Mitigation**: Appendix A is drawn from AGENTS.md's conventions and hot
  rules and from the coding and testing sections of ~/.claude/CLAUDE.md. The
  eval's a01 case and the three post-release transcripts are read for it. The
  rollback is one frontmatter line.
- **Risk**: the frontmatter ships before the hook, and reviewers run with
  neither CLAUDE.md nor the rules.
  **Mitigation**: the release order below. The frontmatter commit does not
  land on develop until the hook commit is on develop and in the same release
  candidate.
- **Risk**: a plugin with cut bodies runs against an older `nx` whose hook
  has no protocol block.
  **Mitigation**: the plugin and the package ship together in a conexus
  release. The cost on a mismatched install is lost guidance (no pre-flight
  reads), not a broken agent.
- **Risk**: a Claude Code client older than 2.1.271 rejects the unknown key.
  **Mitigation**: Phase 0 checks this. The assumed behaviour is that the key
  is ignored, so the agent gets CLAUDE.md plus the rules file: duplicated
  rules, none missing.
- **Risk**: body cuts change reviewer behaviour in a way the eval suite does
  not see, because only a01 dispatches an in-scope agent (research 8).
  **Mitigation**: the transcript reading in Phase 3, and the optional
  agent-outcome cases for Sam at accept.

### Failure Modes

- Rules file missing or over the cap: the injected line says so, the reviewer
  works without it, and `nx settings check` reports the problem. Visible in
  the transcript.
- Path outside the repository: refused as a settings problem; nothing injected.
- `omitClaudeMd` ignored (old client): today's behaviour plus the rules file.
- Hook import failure: `_audience` falls back to `project_text` returning
  `None` (the module's existing fallback), so nothing is injected; the
  reviewer has neither CLAUDE.md nor rules. This is the one silent case, and
  it is the existing behaviour for every project setting the hook reads.

## Implementation Plan

### Prerequisites

- [ ] Sam accepts this RDR; the epic and one child bead per phase are created
  at accept (ruling item 5).
- [ ] Phase 0 is done and its outcome is recorded.
- [ ] The before-run eval baseline exists (done: research 5).

### Minimum Viable Validation

Two things, both in scope. First, the after-run of the 25-case eval suite
meets the pass bar in Validation, run with the cut bodies, the frontmatter
and a branch-built hook. Second, after the release, three reviewer
transcripts dispatched from the nexus directory show the CLAUDE.md attachment
gone, the rules file present after its label, and a first turn within the
expected range.

### Phase 0: Probe from the nexus directory (no repo edit)

The 2026-11-29 probe ran in a throwaway directory with no AGENTS.md and no
MEMORY.md, so it could not show what `omitClaudeMd` does to either.

1. Copy `conexus/` to a scratchpad as before, with variants (a) as-is, (b)
   `omitClaudeMd: true` and (d) `omitClaudeMd` plus Skill disallowed, on
   code-review-expert.
2. From a nexus linked worktree, run one read-only dispatch per variant
   (the probe's `claude -p` command, with the worktree as the working
   directory) on a file under `tests/`, so a nested `tests/CLAUDE.md` load and
   a path-scoped `.claude/rules/` file can show up. Repeat (a) and (b) once
   from the primary checkout's path, read-only, because the auto memory path
   is keyed to the directory.
3. For each run, record from the subagent transcript: which instruction files
   arrive (user CLAUDE.md, AGENTS.md, AutoMem, `.claude/rules/*`, nested
   `tests/CLAUDE.md` after a read), the skill listing, and the first-turn
   tokens.
4. Check the version floor and old-client behaviour in the Claude Code
   changelog.
5. Check how an eval run can use a branch-built `nx` (a scratch tool
   directory first on PATH, or a launcher override) without changing Sam's
   install; prove it on one case.

Done when a table per variant is in T2 and one outcome below is chosen.

Outcomes, and what each does to the plan:

- **O1. All instruction files drop** (user CLAUDE.md, AGENTS.md, AutoMem):
  the rules file carries Appendix A sections A, B and C. Expected saving is
  the full 54-55 KB.
- **O2. CLAUDE.md files drop, AutoMem stays**: section C goes from the rules
  file (MEMORY.md still arrives); the saving is about 48 KB.
- **O3. Only the user's CLAUDE.md drops; AGENTS.md stays**: section A goes
  from the rules file; the file holds only Sam's personal rules (section B),
  and the saving is about 22 KB.
- **O4. Nothing drops in the nexus directory**: `omitClaudeMd` delivers
  nothing here. Phases 1 and 2 keep the protocol block and the body cuts;
  the frontmatter and the rules file are dropped, and this RDR goes back to
  draft for that half.
- **Nested files**: if a nested `tests/CLAUDE.md` or a path-scoped rule stops
  loading under `omitClaudeMd`, the rules file gains one line telling the
  reviewer to read the `AGENTS.md` of the module it reviews.

### Phase 1: Hook and setting (src; ships in the PyPI package)

Tests first, in the three RDR-259 fixtures (plain, project-strict,
user-strict):

1. `subagent_rules` row in `SETTINGS`; path checks and problem reporting.
2. `_OMIT_CLAUDE_MD_TYPES`, `_subagent_rules_section`, and the section in
   `run()`.
3. `_AGENT_PROTOCOL` for `conexus:` types, replacing `_RELAY` and
   `_NX_TIERS` for those types only.
4. Audience entries, `docs/settings.md` row, changelog fragment.
5. nexus's `.nexus/subagent-rules.md` from Appendix A, cut to the Phase 0
   outcome. `.nexus/project.json` gains the key only after a release with
   this hook is installed: an older reader would report an unknown key.

Review: code-review-expert and substantive-critic, then test-validator.
Native Windows before the push (AGENTS.md rule 14; `src/nexus/hooks/**` is in
the Windows set). Done when the tests are green on macOS and Windows and the
byte budget test passes unchanged.

This phase is safe to ship alone: while CLAUDE.md still loads, the rules file
only repeats rules the agent already has.

### Phase 2: Agent bodies and frontmatter (plugin)

1. Cut each of the ten bodies to 8,192 bytes or less (`wc -c`), keeping the
   role text and the mandatory output blocks named in Technical Design. Update
   or delete the agent-text tests the cuts break
   (`tests/test_agent_conditional_wording_lint.py`,
   `tests/test_plan_audit_guidance_lint.py`); a test pinning a removed
   sentence is deleted with the sentence, not rewritten to pin a new one.
2. Add `omitClaudeMd: true` to the five read-only agents.
3. Run the after-run of the eval suite (Validation) with the cut plugin copy
   and the branch-built hook. Compare run for run with the baseline.

Review: both reviewers on the cuts, with the eval results in the brief.
Done when the pass bar is met.

### Phase 3: Release and activation

1. Release (Sam): one conexus release carrying Phase 1 and Phase 2, or
   Phase 1 in an earlier release. Never Phase 2 in a plugin-only release ahead
   of Phase 1.
2. After the release is installed: set `subagent_rules` in nexus's
   `.nexus/project.json` (one commit, no release).
3. Read three reviewer transcripts dispatched from the nexus directory:
   CLAUDE.md attachment absent (or as the Phase 0 outcome says), rules file
   present after its label, first-turn tokens within the expected range.

Done when the three transcripts are read and recorded in T2.

### Release order and RDR-260

The plan (fix 1.1 and fix 3.2) puts RDR-260's first implementation phase and
this RDR's body cuts in one plugin release. That still works, with one hard
constraint: the `omitClaudeMd` frontmatter ships with the hook or after it,
never before. The recommended vehicle is one conexus release (plugin and PyPI
package) carrying RDR-260 phase 1.1 and this RDR's Phases 1 and 2. Neither RDR
waits for the other: if one is ready first, it ships in a release without the
other. The frontmatter key needs Claude Code 2.1.271 or later; on an older
client it is ignored (assumed, Phase 0 step 4) and the agent behaves as
today, with the rules file added.

### Rollback

- `omitClaudeMd`: delete one frontmatter line per agent; plugin release.
- Rules file: remove the `subagent_rules` key from `.nexus/project.json`; one
  commit, no release, effective at the next dispatch.
- Body cuts and protocol block: revert the commits; conexus release.

### Day 2 Operations

| Resource | List | Info | Delete | Verify | Backup |
| --- | --- | --- | --- | --- | --- |
| `.nexus/subagent-rules.md` | N/A (one tracked file) | `nx settings check` names the file and its size | Remove the key, then the file | `nx settings check`; a reviewer transcript | git |
| `subagent_rules` key | `nx settings check` | Same | Edit `project.json` | Same | git |

### New Dependencies

None.

## Test Plan

- **Scenario**: project-strict repo whose `project.json` names a rules file;
  hook payload `agent_type: conexus:code-review-expert`. — **Verify**: the
  output holds the file's text after its provenance label.
- **Scenario**: the same payload in a plain repo. — **Verify**: no rules
  section, no label.
- **Scenario**: key set, file missing. — **Verify**: one line naming the path
  and "missing"; no traceback.
- **Scenario**: file over 8,192 bytes. — **Verify**: not injected; the line
  gives the size.
- **Scenario**: value `../outside.md`, an absolute path, and a symlink out of
  the repo. — **Verify**: each refused; `nx settings check` reports it.
- **Scenario**: `agent_type: conexus:developer` with the key set. —
  **Verify**: no rules section.
- **Scenario**: for each agent file under `conexus/agents/` whose frontmatter
  sets `omitClaudeMd: true`, the hook with that agent type and the key set. —
  **Verify**: the rules section is present (a behaviour test of the hook that
  also catches a frontmatter and constant set that drift apart).
- **Scenario**: a `conexus:` dispatch and a non-conexus dispatch. —
  **Verify**: the first gets `_AGENT_PROTOCOL` and not `_RELAY`; the second
  gets `_RELAY` as today.
- **Scenario**: the existing byte budget test. — **Verify**: passes with its
  budget unchanged.
- **Scenario**: the 25-case eval suite after Phase 2. — **Verify**: the pass
  bar below.

## Validation

### Testing Strategy

The eval suite is the behaviour test (Sam's item 8). The baseline is recorded
(research 5); the after-run repeats the recorded command with the cut plugin
copy (same flags, same `-j 4`, new output paths). Pass bar, stated before the
after-run:

1. a01-review-gate-dispatch passes 3 of 3. It is the one case that
   dispatches an in-scope agent.
2. Overall score 0.93 or higher (baseline 0.968).
3. No case that scored 1.00 in the baseline passes fewer than 2 of 3.
4. A case that drops two runs or more against its baseline is run again
   (three more runs) and judged on all six. A case still down is a blocker:
   fix the cut or restore the text, then rerun the case.

The four cases below 3 of 3 in the baseline are compared, not gated: they did
not pass in the baseline either.

### Performance Expectations

The plan expected a reviewer's first turn in the nexus directory to fall from
about 81k to about 60-65k tokens under outcome O1. For a rough check: about
50 KB of instruction text and about 14 KB of repeated protocol go, the rules
file (3.8 KB) and the protocol block (about 1.5 KB) add about 5 KB, and at about 4 bytes a token
that is about 14-15k tokens fewer. The Phase 3 transcripts should show 63k to
68k under O1. Above 72k means the trim did not land and goes back to Phase 0's
table to find out why.

## Finalization Gate

### Contradiction Check

The audit's preamble figure (84 KB, about 21k tokens) disagrees with the
re-measure (78-83k tokens, research 6). This RDR uses the re-measure; the
audit left out the skill listing, deferred tools and tool schemas. The
sub-agents doc says auto memory is not loaded into subagents; the transcripts
show it is (research 2). The design follows the transcripts, and Phase 0
settles what `omitClaudeMd` does to it. The plan's fix 3.2 said "the eval
subset passes before and after"; Sam's item 8 replaced the subset with the
full 25-case suite, and this RDR follows the ruling. The plan named Skill
removal for reviewers as part of the design; it is not in Sam's rulings, so
it is an option below, not a decision. No other contradiction found between
the research, the rulings and the design.

### Assumption Verification

Four critical assumptions are listed. One is verified (the rules fit in 8 KB:
Appendix A is 3,757 bytes). Three are verified in Phase 0 before any code: the
nexus-directory behaviour of `omitClaudeMd` (a spike, with a planned branch
for each outcome), the old-client behaviour (the Claude Code changelog), and
the branch-built hook in the eval run (a one-case spike). The plugin-agent
behaviour in a plain directory is verified by spike (research 1).

#### API Verification

| API Call | Library | Verification |
| --- | --- | --- |
| `omitClaudeMd: true` in plugin agent frontmatter | Claude Code 2.1.332 | Spike (research 1); precedent `line-editor` (research 9) |
| `disallowedTools: [Skill]` drops the skill listing | Claude Code 2.1.332 | Spike (research 1) |
| `omitClaudeMd` version floor 2.1.271 | Claude Code | Docs Only (research 7); Phase 0 step 4 |
| `_audience.Setting`, `project_text`, `provenance_label` | nexus | Source Search (research 4) |
| SubagentStart `additionalContext` | Claude Code | In use today (`subagent_start.run`) |

### Scope Verification

The Minimum Viable Validation is in scope: the eval after-run is Phase 2's
exit, and the three transcripts are Phase 3's exit. Neither is deferred to a
later RDR.

### Cross-Cutting Concerns

- **Versioning**: the frontmatter key needs Claude Code 2.1.271 or later; an
  older client is assumed to ignore it (Phase 0 checks). Plugin and package
  ship together (Release order).
- **Build tool compatibility**: N/A.
- **Licensing**: N/A.
- **Deployment model**: a conexus release (Sam) for the hook and the plugin;
  the nexus key is a commit after that release is installed.
- **IDE compatibility**: N/A.
- **Incremental adoption**: Phase 1 is safe alone; a project with no key sees
  only the protocol block change.
- **Secret/credential lifecycle**: N/A. The rules file is tracked text; the
  path check stops it from reading a file outside the repository.
- **Memory management**: N/A (one file, at most 8 KB).

### Proportionality

The change is three edits (a setting, a hook section and a protocol block,
and ten agent files) with a probe and an eval run around them. The document
is long for that because of Phase 0's four outcomes and the appendix, which
is the rules file's first draft. The appendix could move to the file itself
once Phase 1 creates it.

## For Sam at accept

1. **The skill listing (not in your rulings).** The listing is 34,958 B in
   the probe. Disallowing the Skill tool removes it: code-review-expert's
   first turn went from 55,859 to 46,611 tokens (about 9k), and with
   `omitClaudeMd` as well, from 47,449 to 36,606. The cost: those agents can
   no longer load a skill. Options: (a) leave Skill on all five; (b) disallow
   it on the two reviewers only; (c) disallow it on all five. Each is one
   frontmatter line per agent and reversible. Phase 0 gives the nexus-
   directory numbers.
2. **The eval pass bar.** The four conditions under Validation, stated before
   the after-run. Changing them after the run is your call.
3. **Agent-outcome cases (beyond item 8).** Only a01 dispatches an in-scope
   agent, and no case grades a reviewer's hand-back. Option: add three cases
   (a reviewer's verdict block and blocker count, a critic that catches a
   seeded spec drift, a test-validator that names a test that cannot fail),
   run each before and after the cuts. Or keep to the 25 as ruled.
4. **The release vehicle.** Recommended: one conexus release carrying RDR-260
   phase 1.1 and this RDR's Phases 1 and 2. Alternative: Phase 1 first, in
   the next PyPI release, and Phase 2 after it. Never the frontmatter ahead
   of the hook.
5. **Beads.** Per item 5, the epic and one bead per phase (0 to 3) are created
   at accept.

## Out of Scope

- Removing or trimming skills, the deferred-tool list or the harness prompt.
- A user-level rules key.
- Trimming AGENTS.md or ~/.claude/CLAUDE.md themselves.
- Code-writing agents' CLAUDE.md.

## References

- T2 `nexus/sam-ruling-process-fixes-2026-11-29` (items 5, 7, 8)
- T2 `nexus/process-fixes-plan-2026-11-29` (fix 3)
- T2 `nexus/subagent-context-probe-2026-11-29`
- T2 `nexus/conexus-evals-baseline-2026-11-29`
- T2 `nexus/process-effectiveness-audit-2026-11-29`
- T2 `nexus_rdr/261-research-1` to `261-research-9`
- `src/nexus/hooks/subagent_start.py`, `src/nexus/hooks/_audience.py`
- `tests/plugin-audience.yaml`, `tests/hooks/test_subagent_start_byte_budget.py`
- `conexus/agents/*.md`, `conexus/resources/agent-shared/`, `conexus/evals/`
- `prose-edit/agents/line-editor.md` (precedent)
- RDR-258, RDR-259, RDR-260

## Appendix A: first draft of `.nexus/subagent-rules.md`

The file the hook injects into the five read-only agents in nexus. Each rule
names its source as `file:line` at develop `cf57a36f81` (and
`~/.claude/CLAUDE.md` as read on 2026-11-29). ~/.claude/CLAUDE.md is Sam's
file; this copies from it and does not replace it. Phase 0's outcome decides
which sections ship: O1 all three, O2 A and B, O3 B only. 3,757 bytes as
drafted.

```markdown
# Rules for reviewers in this repository

You were started without CLAUDE.md. These are the rules from it that a review
applies. Each names its source; read the source when a rule is unclear.

## A. Project rules (AGENTS.md)

- Python 3.12+; type hints on every public API, module-level constants too. (AGENTS.md:56-57)
- No ORM; raw SQL. (AGENTS.md:58)
- Composition over inheritance; protocols, not deep hierarchies; constructor injection, no singletons or service locators. (AGENTS.md:59)
- TDD: the test file before the implementation; deterministic tests: seeded randomness, fixed clocks, port 0. (AGENTS.md:60)
- A gate that skip-passes when its dependency is absent carries a non-vacuity assert; a sweep that found nothing is a failure. (AGENTS.md:61-64)
- Integration over mocks: hit real substrates; new persistence tests hit PG. (AGENTS.md:65)
- Structured logging only (structlog); never print() in library code; CLI commands use click.echo(). (AGENTS.md:66)
- NO new SQLite, in any mode. A diff adding SQLite DDL or a new sqlite3.connect substrate is a Critical. (AGENTS.md:73)
- No new file over its size cap (source 1,500 lines, tests 1,000); before adding to a file already over it, the touched area moves to its own module first. (AGENTS.md:76)
- Changelog entries go in changelog/unreleased/<bead-id>.md, never under [Unreleased] in CHANGELOG.md. (AGENTS.md:77)
- Never git add -A or git add .; stage by explicit path. (AGENTS.md:78)
- No AI attribution in commits. (AGENTS.md:80)
- Never delete an RDR file; closing is a status flip. Closed vocabularies are checked tables in src/nexus/tables/. (AGENTS.md:81)
- A finding is answered by fixing the behaviour and adding a behaviour test of the product, never by a new check. A new accounting check (ratchet, ceiling, census, ledger, text pin) lands in report mode with an owner, the incident it answers and, if numeric, an alarm line. Triage each finding as a ship-blocker or a bead, never both. (AGENTS.md:82)
- The plugin's process is product; nexus specifics are leaks. A hook, rule or injected text reaches every user unless a setting turns it on; nexus-only names, branches, hosts and ids live in nexus's config. A new hook registration or module-level text constant is declared in tests/plugin-audience.yaml. (AGENTS.md:83)
- Full MCP tool names (mcp__plugin_<plugin>_<server>__<tool>). (AGENTS.md:84)
- Daemon-lifecycle fixes land in src/nexus/daemon/service_registry.py, never one tier's copy. (AGENTS.md:86)
- Reviewing code in a module that has its own AGENTS.md (src/nexus/catalog, db, mcp, daemon; docs/rdr; tests): read it before judging the diff. (AGENTS.md:52)

## B. Personal rules Sam applies (~/.claude/CLAUDE.md)

- Minimal abstraction: extract only when repetition is proven. (~/.claude/CLAUDE.md:103)
- Raw SQL over ORMs. (~/.claude/CLAUDE.md:104)
- Functional gates are self-provisioning scripts, never ambient machine state. (~/.claude/CLAUDE.md:111)
- Let the LICENSE file speak: SPDX header on source files where conventional; no headers on config, agent or skill markdown, or generated files. (~/.claude/CLAUDE.md:141)
- No AI attribution in commits: no "Generated with Claude", no Co-Authored-By: Claude, no AI emoji; bead references. (~/.claude/CLAUDE.md:188)
- Prose under review (docs, RDRs, commit messages): plain verbs, named sources; no bolded verdict lead-ins, no one-line codas, no "X. Not Y." pairs. (~/.claude/CLAUDE.md:76)
- A cd guard ends at the first ";": a script line `cd X && a ; b` runs b in the old directory. Flag it in any shell under review. (~/.claude/CLAUDE.md:163-166)

## C. Rules from Sam's memory index (MEMORY.md)

- A residual found while working is fixed, not filed. (MEMORY.md:9)
- No em dashes in written records. (MEMORY.md:23)
```

Rules in section B that AGENTS.md already states (composition, constructor
injection, type annotations, structured logging, deterministic tests,
integration over mocks, port 0) are listed once, in section A. Under outcome
O3 they move back into section B, because AGENTS.md then still arrives and
section A is dropped; the B list then gains ~/.claude/CLAUDE.md lines 99-102
and 108-110.

## Revision History

- 2026-11-29: Draft (architect-planner, from the process-fixes plan fix 3 and
  Sam's rulings 5, 7 and 8).
