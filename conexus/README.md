# Nexus Claude Code Plugin

10 agents, 42 skills, session hooks, slash commands, and two bundled MCP servers for software engineering workflows — backed by the [Nexus CLI](https://github.com/Hellblazer/nexus/blob/main/README.md) for semantic search, plan-centric retrieval via `nx_answer`, and knowledge management.

New to Nexus? The [install guide](https://hellblazer.github.io/nexus/) covers setup end to end, and [Getting started](https://hellblazer.github.io/nexus/getting-started.html) walks the first search, memory, scratch, and knowledge lessons; [Working with RDRs](https://hellblazer.github.io/nexus/rdr.html) covers the RDR lifecycle. This file is reference — what the plugin ships, not how to use it.

## Installation

**Marketplace** (recommended). Full walkthrough, prerequisites, and troubleshooting: [install guide](https://hellblazer.github.io/nexus/).

```bash
/plugin marketplace add Hellblazer/nexus
/plugin install conexus@nexus-plugins
```

**Local development** (from the nexus repo checkout):

```bash
claude --plugin-dir ./conexus
```

## Settings

The defaults suit most users. To turn on telemetry, to block an advice row, or to add your own text to what the plugin tells dispatched agents, write one of two JSON files:

- `.nexus/project.json`, tracked in a repository. It can tighten the plugin or add text, and it cannot loosen a rule or turn telemetry on.
- `~/.config/nexus/conexus.json`, yours. It holds the keys only you may set (`telemetry`, `session_state_post`, `t1_nudge`, `board_reminder`, `restart_continuation_check`, `ask_notify_url`) and can also set `advice_block` and `brief_questions` for every repository; `preflight`, `ci_wait`, `credential_helper`, `integration_branch`, `subagent_rules` and `subagent_rules_agents` are project-only.

```json
{ "version": 1, "advice_block": ["whole_disk_scan"], "telemetry": true }
```

`nx settings show` prints what applies in the directory you are in and where each value came from; `nx settings check` prints only the problems. Without `nx`, run `python3 <plugin root>/hooks/scripts/_audience.py show`. Every key, how two values combine and what a bad value does are in [docs/settings.md](https://github.com/Hellblazer/nexus/blob/main/docs/settings.md). The hooks table below names the key that changes each hook.

## Prerequisites

The `nx` CLI and plugin work independently, but the plugin's full agent and skill suite requires:

| Dependency | Required for | Install |
|-----------|-------------|---------|
| **`nx` CLI** | Hook scripts, indexing, and CLI-only operations (agents use MCP tools) | [Install guide](https://hellblazer.github.io/nexus/) |
| **`bd` (Beads)** | Installed by default by the one-command installers (`--no-beads` skips it). Task tracking in the agents, used where a project has a `.beads/` directory | [github.com/gastownhall/beads](https://github.com/gastownhall/beads) |

Run `/conexus:nx-preflight` after installing to verify all dependencies are present.

A fresh `pip install conexus` + `/plugin install conexus@nexus-plugins`
yields a working substrate on first session with no daemon incantation
of any kind: T2 is served by the storage service, which `nx init`
provisions. The plugin's SessionStart hook no longer spawns anything for
T2 — the T2 daemon was retired in favour of that service. For a storage
service that survives reboots independent of Claude Code (recommended for
any host with regular `nx` CLI use), run `nx daemon service install
--autostart` once after install. See
[Container Integration](https://github.com/Hellblazer/nexus/blob/main/docs/container-integration.md) for the full
story.

**Companion plugin:**
- **[sn](https://github.com/Hellblazer/nexus/blob/main/sn/README.md)** — Serena (LSP code intelligence) + Context7 (library docs) with SubagentStart guidance injection. Install separately: `/plugin install sn@nexus-plugins`.

**Also required:**
- Python 3.12–3.13 (for hook scripts)

## What You Get

- **10 agents** matched to task complexity: opus for reasoning, sonnet for implementation, haiku for utility. The three MCP-tool redirect stubs (`knowledge-tidier`, `plan-auditor`, `plan-enricher`) were deleted (nexus-cnzei.4) — call `nx_tidy` / `nx_plan_audit` / `nx_enrich_beads` directly
- **42 skills** — infrastructure standalone, RDR-078 verb skills, MCP-tool pointer skills (RDR-080), agent-dispatcher skills, and RDR workflow skills
- **5 standard pipelines** — feature, bug, research, onboarding, architecture (`plan-auditor` / `plan-enricher` / `knowledge-tidier` steps now direct MCP tool invocations per RDR-080)
- **Session hooks** — print the T1 contract, due threads and one `nx brief me` index line at session start (T2 notes and ready beads are read with `memory_search` and `bd ready`), prime beads where the beads plugin is off, warn when T2 is unreachable, health-check dependencies
- **Permission auto-approval** — the nexus and nexus-catalog MCP tools (and `sequentialthinking`) skip the confirmation prompt, except `daemon_uninstall`, `setup` and `setup_status`; the plugin never auto-approves a Bash command
- **Two bundled MCP servers** — `nexus` (50 tools: search, query, store, memory, scratch, plans, traverse, scoped/graph-hop search, and orchestration tools including `nx_answer` for plan-centric retrieval, whose plans run the 10 LLM-backed operators) and `nexus-catalog` (10 catalog tools) — plus `sequential-thinking`, a standard-library Python server started through uv

### Pick your entry point

New to Nexus? Follow [Getting started](https://hellblazer.github.io/nexus/getting-started.html) instead — it walks these in order, with what you'll see at each step. To learn by doing, paste [the prompt at the top of Getting started](https://hellblazer.github.io/nexus/getting-started.html#paste-prompt) into Claude Code. This table is a lookup once you already know your way around.

| Goal | Start here |
|------|-----------|
| Learn Nexus one lesson at a time | `/conexus:tutorial` |
| Explore an unfamiliar codebase | `/conexus:analyze-code` |
| Plan a feature or component | `/conexus:brainstorming-gate` → `/conexus:create-plan` |
| Debug a failure | `/conexus:debug` (after 2–3 failed attempts) |
| Review code before committing | `/conexus:review-code` |
| Research an unfamiliar topic | `/conexus:research` |
| Document a technical decision | `/conexus:rdr-create` → `/conexus:rdr-research` → `/conexus:rdr-accept` |
| Index PDFs into semantic search | `/conexus:pdf-process` |
| Not sure which agent to use | Read the `orchestration` skill (routing tables, review gate, skill routing) |

The slash commands in this table are for you to type. They are hidden from the model's skill listing (`disable-model-invocation: true`), so the model reaches the same work through the agent or skill each one wraps (the `debugger`, `code-review-expert`, `test-validator` and `developer` agents; the `strategic-planning`, `codebase-analysis` and `research-synthesis` skills); the `/conexus:rdr-list` table is `nx rdr preamble rdr-list` to the model.

## Directory Structure

```
conexus/
├── agents/
│   └── *.md                 # 10 agent definitions
├── resources/
│   ├── agent-shared/        # Shared resources referenced by all agents (not agent-discoverable — nexus-cnzei.4)
│   │   ├── CONTEXT_PROTOCOL.md  # Standard relay/context exchange protocol
│   │   ├── ERROR_HANDLING.md    # Common error patterns and recovery
│   │   ├── MAINTENANCE.md       # How to maintain/update agents
│   │   ├── README.md            # agent-shared directory guide (this section)
│   │   └── RELAY_TEMPLATE.md    # Canonical relay message format
│   └── rdr/                 # RDR templates and post-mortem scaffolding
├── daemon/                  # Service autostart unit templates (launchd plist, systemd unit)
├── evals/                   # Plugin eval suites
├── launch/                  # nx_launch.py: finds the CLI program a hook entry names and runs it
├── mcp/                     # sequential_thinking.py (the bundled stdlib server)
├── plans/                   # Builtin plan templates (plans/builtin/*.yml) seeded into the plan library
├── commands/
│   └── *.md                 # Slash commands (/conexus:research, /conexus:create-plan, /conexus:review-code, etc.)
├── hooks/
│   ├── hooks.json                     # Hook event → script wiring (source of truth)
│   └── scripts/                       # Plugin-resident hooks and shared helpers.
│       │                              # Most hooks now live in the conexus WHEEL
│       │                              # (nexus.hooks.*) — see the table below.
│       ├── version_lockstep_hook.py   # SessionStart(startup): plugin↔CLI version skew
│       ├── mailbox_drain.py           # UserPromptSubmit: render mail addressed to this session
│       ├── compact_checkpoint.py      # PreCompact / PostCompact / SessionStart(compact) / SessionEnd(clear): write down and
│       │                              # re-inject the session's working state across a compaction
│       ├── stop_wake_guard.py         # Stop: continue a turn once when it ends promising a later check
│       │                              # or timed step with nothing armed to wake it
│       ├── version_lockstep_action.py # Detached, extras-preserving reinstall the lockstep
│       │                              # hook dispatches
│       ├── routing/                   # PreToolUse(Bash) guards + their shared _lib.py
│       ├── nx_setup_notice.py         # SessionStart: report the first-of-eight setup state (RDR-228)
│       ├── settings_notice.py         # UserPromptSubmit: a settings file problem on the first prompt (RDR-259), a lost session start on any prompt
│       ├── _lost_start.py             # Shared helper: the session-start runs of this Claude process that did not finish
│       ├── _interpreter.py            # Shared helper: re-exec under an interpreter that
│       │                              # can serve the hook (3.12 floor, and the
│       │                              # generation python that can import nexus)
│       ├── _endpoint_resolve.py       # Shared helper: stdlib endpoint precedence
│       ├── _append_atomic.py          # Shared helper: stdlib append to a shared log without losing lines (Windows)
│       ├── _tuple_size_limits.py      # Shared helper: stdlib tuple size caps
│       ├── _tuple_sender.py           # Shared helper: stdlib sender label, unverified / unattested / agent mail (mirror of nexus.tuple_sender)
│       ├── _hook_logging.py           # Shared helper: configure logging before nexus imports
│       ├── _cli_lookup.py             # Shared helper: find the nx CLI's install directory
│       ├── _exec_path.py              # Shared helper: PATH for a launched program
│       ├── _identity_lookup.py        # Shared helper: this session's identity
│       ├── _resume_pointer.py         # Shared helper: the /clear resume pointer in identity scratch
│       ├── _session_facts.py          # Shared helper: session id and source from the hook payload
│       └── nx_hook_shim.py            # Runs `nx-hook <verb>` so an older CLI cannot block a session
├── .mcp.json                # Bundled MCP servers (nexus storage + sequential-thinking)
├── registry.yaml            # Single source of truth: agents, pipelines, aliases
├── CHANGELOG.md             # Version history (Keep a Changelog format)
└── skills/
    ├── brainstorming-gate/  # Standalone: design gate before implementation
    ├── catalog/             # Standalone: catalog operations + link graph patterns
    ├── cli-controller/      # Standalone: tmux-based interactive CLI control
    ├── nexus/               # Standalone: CLI reference (all tiers)
    ├── serena-code-nav/     # Standalone: navigate code by symbol (definitions, callers, renames)
    ├── writing-nx-skills/   # Standalone: plugin authorship guide
    ├── orchestration/       # Standalone: routing reference
    ├── mailbox/             # Standalone: RDR-205 mailbox/<address> tuple-space convention
    ├── proactive-work/      # Standalone: opt-in team assignments and recovery after acknowledgement
    ├── peer-messaging/      # Standalone: messaging other sessions and agents, sharing one machine
    ├── composition-probe/   # Standalone: runtime composition smoke test for coordinator beads
    ├── finishing-branch/    # Standalone: guide branch completion
    ├── git-worktrees/       # Standalone: isolated workspace setup via git worktrees
    ├── phase-review-gate/   # Standalone: cross-walk RDR §Approach against closing beads
    ├── receiving-review/    # Standalone: technical evaluation of code review feedback
    ├── asks/                # Standalone: work the user's structured asks (RDR-245)
    ├── upgrade/             # Standalone: preview and run `nx upgrade`
    ├── tumbler-footnotes/   # Standalone: nx://catalog links to GFM footnotes
    │
    │   # RDR-078 verb skills (call nx_answer with a verb)
    ├── design-to-code-trace/ # verb: research / design / architecture (dimensions={verb:research};
    │                         # renamed off bare 'research', nexus-cnzei.4)
    ├── decision-drift-review/ # verb: review / critique / audit change-set (dimensions={verb:review};
    │                         # renamed off bare 'review', nexus-cnzei.4)
    ├── analyze/             # verb: analyze / compare across corpora
    ├── why-was-this-written/ # verb: debug / failing-path investigation (dimensions={verb:debug};
    │                         # renamed off bare 'debug', nexus-cnzei.4)
    ├── document/            # verb: document coverage / authoring
    ├── plan-first/          # gate: reduce-from-many retrieval goes through nx_answer
    │
    │   # RDR-080 pointer skills (dispatch a specific MCP tool — no agent spawn)
    ├── knowledge-tidying/   # → mcp__plugin_conexus_nexus__nx_tidy
    ├── enrich-plan/         # → mcp__plugin_conexus_nexus__nx_enrich_beads
    ├── plan-validation/     # → mcp__plugin_conexus_nexus__nx_plan_audit
    │
    │   # Agent-dispatcher skills (code-review-expert, debugger, developer and
    │   # test-validator have no skill: their /conexus: commands dispatch the agent)
    ├── codebase-analysis/   # → codebase-deep-analyzer agent
    ├── deep-analysis/       # → deep-analyst agent
    ├── substantive-critique/# → substantive-critic agent
    ├── architecture/        # → architect-planner agent
    ├── research-synthesis/  # → deep-research-synthesizer agent
    ├── strategic-planning/  # → strategic-planner agent
    │
    │   # RDR workflow skills
    ├── rdr-create/          # RDR: create new RDR from template
    ├── rdr-gate-checklist/  # RDR: quality gate before finalizing
    ├── rdr-fix-checklist/   # RDR: fix a gated RDR's findings before re-gating
    ├── rdr-accept-checklist/ # RDR: accept a gated RDR
    ├── rdr-close/           # RDR: close RDR, bead advisory
    ├── rdr-show/            # RDR: show RDR details
    ├── rdr-research/        # RDR: delegate research to agents
    └── rdr-audit-checklist/ # RDR: audit project RDR lifecycle
```

## Standalone Skills (26)

Skills that dispatch a tool or agent directly — no relay to a full sub-agent.
This includes RDR-078 verb skills, RDR-080 MCP-tool pointers, and infrastructure skills.

### Verb skills (RDR-078) — `nx_answer` with `dimensions={verb: ...}`

| Skill | Purpose |
|-------|---------|
| design-to-code-trace | Design / architecture / planning — walks RDR/prose into code (renamed off bare `research`, nexus-cnzei.4) |
| decision-drift-review | Critique / audit against decision history for a change set (renamed off bare `review`, nexus-cnzei.4) |
| analyze | Cross-corpus analysis and synthesis |
| why-was-this-written | Design intent behind a failing code path (renamed off bare `debug`, nexus-cnzei.4) |
| document | Documentation authoring or coverage audit |
| plan-first | Retrieval gate — a reduce-from-many-documents question goes through `nx_answer`, which matches a saved plan first |

### MCP-tool pointer skills (RDR-080)

| Skill | Delegates to |
|-------|--------------|
| knowledge-tidying | `mcp__plugin_conexus_nexus__nx_tidy` — knowledge consolidation |
| enrich-plan | `mcp__plugin_conexus_nexus__nx_enrich_beads` — bead context enrichment |
| plan-validation | `mcp__plugin_conexus_nexus__nx_plan_audit` — plan audit |

### Infrastructure skills

| Skill | Purpose |
|-------|---------|
| asks | Work the user's structured asks through `nx ask`: queue, echo-back, send with the user's own words, report (RDR-245) |
| brainstorming-gate | Design gate — requires exploration and user approval before implementation |
| catalog | Catalog operations + link graph patterns — resolve, link, context, seed |
| cli-controller | Expert guidance for controlling interactive CLI applications via tmux |
| composition-probe | Runtime composition smoke test for coordinator beads |
| finishing-branch | Guide branch completion — verify tests, present merge/PR/keep/discard |
| git-worktrees | Isolated workspace setup via git worktrees with safety verification |
| mailbox | RDR-205 mailbox/<address> tuple-space convention — send with `mailbox_send`, drain by tuple_in before hand-back |
| nexus | Nexus CLI reference for all tiers (T1/T2/T3) |
| proactive-work | Ask `/conexus:proactive-work` to pick up assignments from named peers. Specify the project, allowed tasks, interval and stop condition. On hosts without a session scheduler, pickup runs on the next ordinary turn. |
| peer-messaging | Messaging other sessions and dispatched agents: channel choice, acknowledgement, trust boundary, sharing one machine |
| orchestration | Agent routing reference — routing tables, pipeline templates, the review gate, skill routing, working rules |
| phase-review-gate | Phase-boundary checklist — cross-walk RDR §Approach against closing beads to catch silent scope reduction |
| receiving-review | Technical evaluation of code review feedback |
| serena-code-nav | Navigate code by symbol — definitions, callers, type hierarchies |
| tumbler-footnotes | Convert `nx://catalog/<tumbler>` links to GFM footnotes (or check/reverse them) with `nx catalog footnotes` |
| upgrade | Shows what `nx upgrade` would converge, then runs it |
| writing-nx-skills | Guide for authoring conexus plugin skills |

## Agents (10)

See [`registry.yaml`](./registry.yaml) for full metadata (model, triggers, predecessors/successors).

### Active agents (10)

| Agent | Skill | Command | Model | Purpose |
|-------|-------|---------|-------|---------|
| architect-planner | architecture | `/conexus:architecture` | opus | Software architecture design, execution plans |
| code-review-expert | none | `/conexus:review-code` | sonnet | Code quality, security, best practices |
| codebase-deep-analyzer | codebase-analysis | `/conexus:analyze-code` | haiku | Architecture, patterns, dependency mapping |
| debugger | none | `/conexus:debug` | opus | Hypothesis-driven debugging |
| deep-analyst | deep-analysis | `/conexus:deep-analysis` | opus | Complex problem investigation, root cause |
| deep-research-synthesizer | research-synthesis | `/conexus:research` | haiku | Multi-source research with synthesis |
| developer | none | `/conexus:implement` | sonnet | TDD implementation, test-first methodology |
| strategic-planner | strategic-planning | `/conexus:create-plan` | opus | Implementation planning, task decomposition |
| substantive-critic | substantive-critique | `/conexus:substantive-critique` | sonnet | Constructive critique of plans/designs/code |
| test-validator | none | `/conexus:test-validate` | haiku | Test coverage and quality validation |

### Retired stub agents — call the MCP tool directly (RDR-080, deleted nexus-cnzei.4)

`knowledge-tidier`, `plan-auditor`, and `plan-enricher` were 40-line stubs that
did nothing but redirect to an MCP tool. They were deleted outright rather
than kept as a redirect layer — the corresponding pointer skills
(`knowledge-tidying`, `plan-validation`, `enrich-plan`) document the same call
shape without an agent-dispatch detour.

| Former stub agent | Replacement | Call shape |
|------------|-------------|------------|
| knowledge-tidier | nx_tidy | `mcp__plugin_conexus_nexus__nx_tidy(topic=..., collection="<subject>")` |
| plan-auditor | nx_plan_audit | `mcp__plugin_conexus_nexus__nx_plan_audit(plan_json=..., context="")` |
| plan-enricher | nx_enrich_beads | `mcp__plugin_conexus_nexus__nx_enrich_beads(bead_description=..., context="")` |

### Removed in RDR-080

`query-planner` + `analytical-operator` were consolidated into the single
`nx_answer` MCP tool (plan-match → plan-run → record).  `pdf-chromadb-processor`
was removed — use `nx index pdf <file>` or the `/pdf-process` slash command.

## Standard Pipelines

Defined in `registry.yaml`:

- **feature**: strategic-planner → architect-planner → developer → code-review-expert → substantive-critic → test-validator
- **bug**: debugger → developer → code-review-expert → substantive-critic → test-validator
- **research**: deep-research-synthesizer (call `nx_tidy` directly afterwards to consolidate what it stored)
- **onboarding**: codebase-deep-analyzer → strategic-planner
- **architecture**: codebase-deep-analyzer → deep-analyst → strategic-planner → architect-planner

`code-review-expert` and `substantive-critic` both run on every implementation: they
catch different, non-overlapping classes of issue. `nx_plan_audit`, `nx_enrich_beads`
and `nx_tidy` replaced the `plan-auditor`, `plan-enricher`, and `knowledge-tidier`
agents per RDR-080 (the stubs were deleted at nexus-cnzei.4); callers invoke the tool
directly where a plan needs auditing or enriching.

## Hooks

See `hooks/hooks.json` for exact wiring. A `hooks/scripts/...` path below uses
`$CLAUDE_PLUGIN_ROOT` as the plugin root. A bare `hook_*` name is an MCP tool served
by the nexus MCP server out of the conexus wheel (`nexus.hooks.*`), not a file in this
plugin — RDR-215 moved those hooks into the wheel so their logic ships and is tested as
Python. They have no command line to run by hand; `nx-hook <verb>` is the command tier.
A `hooks/scripts/nx_hook_shim.py <verb>` handler runs
`nx-hook <verb>` through a stdlib wrapper: `nx-hook` from conexus 7.55.0 to 7.57.x exits 2
on a verb it does not know, which blocks the session, so any verb one of those CLIs lacks
is wired through the shim, which skips it with a notice instead.

Every `hooks/scripts/...` handler is launched as `uv tool run --directory
${CLAUDE_PLUGIN_ROOT} --no-config --quiet --python >=3.12 python <script>`, never as
`python3 <script>` (nexus-efk2h, RDR-224). Stock Windows has no `python3` on PATH, so a
`python3`-launched hook never fires there; `uv` is already required (sn's hooks use it, and
it installs as `uv.exe`). It is `uv tool run`, not `uv run` (nexus-f9bgu.36): looking for an
interpreter, `uv run` executes a `.venv` Python it finds in its starting directory or any
parent, even with `--no-project`. Started from the hook's cwd that is the project, so a
cloned repository could supply the interpreter that runs every hook; started from the plugin
root it still walks up to `~/.venv` and, on Windows, `C:\.venv`, which any local user can
create (both measured, macOS and Windows 11). A tool environment is built from a uv-managed
or PATH interpreter and never consults a `.venv`. `--python >=3.12` is the floor the
scripts' own guards enforce, so uv never runs them under an older interpreter it finds
first; `--no-config` keeps a `uv.toml` from choosing the interpreter. `--directory` makes a
script's process cwd the plugin root; it takes the project from the payload's `cwd`, else
`CLAUDE_PROJECT_DIR`, and the shim and the launcher start their program in that directory. The first hook run on a machine with no Python 3.12 or newer
makes uv fetch one (uv keeps it outside `UV_CACHE_DIR`, so a seeded cache does not hold it), and every
hook started with it waits on the same uv locks. Measured on macOS, seven hooks started together on
empty directories: 0.1 to 0.2 s with a Python already there, 2.3 s each when uv fetches one, 0.1 s warm;
the Windows gate hosts were slower (nexus-3ya9d). Each `SessionStart` entry's timeout is therefore its own
work budget plus a 30 s cold-start allowance, so Claude Code does not cancel the first session's hooks while
uv starts; a warm hook returns when it is done and pays nothing for the larger limit.
[`test_session_start_cold_start_allowance.py`](https://github.com/Hellblazer/nexus/blob/main/tests/test_session_start_cold_start_allowance.py) pins the rule.

**Known blocking failure.** When uv can find no Python 3.12 or newer and cannot fetch one
(offline, behind a proxy that blocks the download, air-gapped), `uv tool run` exits 2 with
`No interpreter found`. Claude Code treats a hook's exit 2 as blocking on `PreToolUse`
and `UserPromptSubmit`, so six of the twenty-three uv-launched entries (the
three `PreToolUse` guards, the `auto-approve` entry, the mailbox drain, the settings notice) refuse every Bash call, every
edit and write, every conexus tool call and every prompt until Python exists; the `SessionStart` and `SessionEnd`
entries only print the error. The entries are in exec form (`args` is set, so there is no shell), and an
exec-form entry cannot turn a launcher failure into a non-blocking code. The remedy is one
command on that machine: `uv python install 3.12` (online once, then it is cached). A
shell-form wrapper could map the failure to exit 0; it is not used because Claude Code runs
shell-form hooks through Git Bash or PowerShell depending on the machine, and no one string is
correct in both (nexus-f9bgu.36).

**No direct `nx-hook` entries (RDR-228).** `nx-hook` and `nx-session-end-launcher` are programs
of the Nexus CLI. An entry that named one directly failed with "Executable not found" on a
machine that has the plugin and no CLI. Each such entry now starts `launch/nx_launch.py` with
the program and its verb. The launcher finds the program in the CLI's install directory, then
on `PATH`, and runs it; with no CLI it writes one line and exits 0. The table below still
names each handler by its program and verb.

| Event | Handler | Purpose |
|-------|--------|---------|
| `SessionStart` | `hooks/scripts/nx_setup_notice.py` | First in the list. Reports the first of eight states (RDR-228): a setup run is live; the CLI is found and cannot start; the CLI resolves and a service is usable (nothing); a run was interrupted; the last run failed; no CLI (puts the one question with its table of choices: Local, Cloud, CLI only, Not now); a provisioned local service is down; no service is set up. The user's choice is honoured: after "not now" the no-CLI, down, no-service and stale failed or interrupted states are one quiet line naming `/conexus:setup` that asks nothing, and a recorded CLI-only choice makes the last two the same line. Says nothing in a cloud session (`CLAUDE_CODE_REMOTE`), where the servers are not. Starts no process, opens no socket, writes nothing |
| `UserPromptSubmit` (every prompt for a lost session start; settings: first prompt of a session) | `hooks/scripts/settings_notice.py` | When a session start of this Claude process did not finish (cancelled at its limit, or crashed), tells the user at the next prompt what was lost and to run `nx brief me` (or `/clear`, where the session the user is in began with a startup or a clear), once (it moves the marker to `hook-runs/unfinished/`; `_lost_start.py`; one directory listing when there is nothing). When a settings file has a problem (`.nexus/project.json` or `conexus.json`: an unknown or misspelled key, a bad value, a file that cannot be read, no account home), prints one user-visible `systemMessage` naming each file, the problem and the value used, with a "did you mean" for a misspelled key, and one line for the model with the count and the pointer. It is a prompt hook, not a session-start hook, because Claude Desktop shows a prompt hook's message and hides a session-start hook's; the CLI shows both. It speaks on the session's first prompt only (one mark file per session id, so a later prompt exits before reading any settings) and is silent when nothing is wrong. File text in the message is cleaned, quoted and cut to 60 bytes and never reaches the model's line. The pointer is `nx settings show` when the installed `nx` has the `settings` command, else the plugin's own `_audience.py show`; logs each problem once per session; standard library only |
| `SessionStart` | `nx-hook upgrade-auto` | Auto-converge the CLI to the plugin's minimum required version. Spawns `nx upgrade --auto`; the shell form's `2>/dev/null` and its version-skew `|| echo` guidance live in the verb (`nexus.hooks.upgrade_auto`) |
| `SessionStart` | `nx-hook self-gc` | Reap superseded install generations no live process is holding. Spawns `nx self gc` and prints nothing; gc's own record goes to `<config>/logs/install-gc.log` (1 MB, one previous file kept; it names this sweep as the caller and keeps parent commands redacted) (`nexus.hooks.self_gc`) |
| `SessionStart` | `nx-hook preflight` | Silent health check of skill-routed tool reachability; emits a `## nx Preflight: FAILED` marker on gaps (nexus-hwbj), and a `## nx Preflight: SLOW` note when `nx` gives no answer in 3 s. On Windows, and in a cloud session (`CLAUDE_CODE_REMOTE`) on macOS and Linux, an `nx` that belongs to the running `nx-hook`'s own install is not started |
| `SessionStart` | `nx-hook session-start` | Resolve/propagate session id; bind the session to its identity, spawn a detached work-row reap that closes rows whose work ended unrecorded (`NX_WORK_REAP_DISABLED` turns it off) and a detached host sweep that records exited holders gone (`NX_IDENTITY_SWEEP_DISABLED` turns it off); emit the routing guidance imperative (nexus-h33x8.4 — moved here from a pinned `cat` of a skill file so guidance edits ship at PyPI-release/reinstall cadence instead of plugin-release cadence; see `nexus.session_start_guidance`). Each run writes a marker under `<config>/hook-runs/` first, naming its own process, and removes it last; a marker whose process is gone, or that is tagged crashed, is a start that did not finish. The affected session's user is told at its next prompt (`settings_notice.py`, below); a later start says it to the model in one line only once that Claude process is gone, or when no prompt will tell it; a lost start of an unattended run is told to no session; `nx doctor` counts them |
| `SessionStart` | `nx-hook session-context` | Print the T1 contract, the threads due, the identity-notes line and one index line naming `nx brief me` (the T2 memory scan, ready beads, the capabilities block and the Knowledge Map are not printed at start) |
| `SessionStart` | `nx-hook rdr` | Read-only RDR report: the document count, the T2 status breakdown and whether the tree is indexed. It reconciles nothing (the reconcile was deleted, nexus-e19sa) |
| `SessionStart` (matcher `startup`) | `hooks/scripts/version_lockstep_hook.py` | Detect plugin↔CLI version skew (RDR-143); nudge and dispatch a detached, extras-preserving upgrade that takes effect next session |
| `SessionStart` (matcher `startup\|resume`) | `hooks/scripts/nx_hook_shim.py continuation-check` | With the user setting `restart_continuation_check`, or `NX_RESTART_CONTINUATION_CHECK=1` in the launch's environment: for a session launched with a restart continuation, put the verified continuation file into its context, or say why it was refused. For a resumed session, do the same with a handoff it wrote that nothing has consumed, if no prompt was typed since and no other transcript of the project shows it read with `cat`, else say once why it was not used. A fresh start with no restart prompt is not this hook's: `session-start` tells it once, after its bind, that the file is there |
| `SessionStart` (matcher `startup`) | `hooks/scripts/nx_hook_shim.py mcp-connect-wait` | Wait, bounded (15s, inside a 50 s timeout that also covers uv's cold start) and fail-open, for this session's `nx-mcp` to publish its connect marker before turn 1 can outrun the connection; on timeout, says tool-tier hooks will be skipped (RDR-215, nexus-veh77) |
| `SessionEnd` | `nx-session-end-launcher` | Flush session-end bookkeeping (memory, beads, scratch) via a detached grandchild |
| `UserPromptSubmit` | `hooks/scripts/mailbox_drain.py` | Claim, ack and render this session's RDR-205 mailbox rows; the unconditional delivery floor beneath the channel. It also carries the board reminder: on a prompt the user typed, when the session's `threads` board entry has a `needs_sam:` line that names no open ask (free text, or a pointer to an ask that is answered or gone), one line of context after any mail, naming the thread, the text and why it is stale and asking the session to clear it. A pointer to an open ask gets no reminder. A thread beside the drain (`_board_reminder.py`) reads the entry over the drain's own HTTP and imports `nexus` only for its parsing and wording, and only for a prompt the user typed with the setting on; with no `nexus` on the box, no identity, no board entry or no such line it prints nothing, and a failure of either half never touches the other. Mail is written first; a slow board holds the hook's exit for up to 2.5 s by default (4.5 s at most). The hook asks `_interpreter` to re-exec into a generation venv that shares its base python with the running interpreter (`needs_nexus`) only when `board_reminder` is on and the machine has an identity token file; the other scripts keep the real-path rule `board_reminder: false` in `conexus.json` turns it off, and an answer relayed by a peer or typed into another session is not covered |
| `PreCompact` (`manual\|auto`) | `hooks/scripts/compact_checkpoint.py pre` | Write the session's `threads` board entry first (the entry whose body has the `identity: i<n>` line of the identity a token file binds the session id to, found by one full-text search of `threads` (capped at 2 s), then fetching up to 4 hits, newest first by the listing's timestamp, and taking the first whose body really has the line, so the newest wins when two entries carry it; the whole lookup, the title fallback included, stays inside 6 s; failing that, the entry titled exactly the session's name, found through the name in Claude Code's `sessions/*.json` and taken only when its own `identity:` line matches; a prefix match is not used; an entry with only a `session:` line is not found, and a session no token file binds finds none), then the working state from `nx command-context continuation`, run in the session's worktree when the launch directory's repository has one: a worktree named `<session>` or `<session>-<topic>`, ranked when several match by: the launch directory is inside it, the board entry names its path, its branch carries a board `ref:` bead or a child of one, its name is exactly `<session>`, then the most recent git activity (the header says `- worktree: <path>` with up to five `- other worktree: <path> [<branch>], last active <time>` lines, or `none named <session> or <session>-*` when it keeps the launch directory): branch, HEAD, in-progress beads (those the board entry's `ref:` lines name, and their children; the whole list when the board has no `ref:` line, names none of the listed beads, or `bd` is unavailable), uncommitted files, open PRs, recent commits (ready beads and memory titles are left out: the SessionStart group that runs on the same event injects them). Written to `<nexus config dir>/compact-checkpoints/<session_id>.md`, mode 0600 (the temp file `mkstemp` creates), written atomically. A hook input carrying `agent_id` (fired inside a subagent or teammate) is ignored by pre, post and inject, so the parent's checkpoint and restore are never touched. Keeps the last three superseded checkpoints per session. It prunes by mtime: a current checkpoint no compaction has used yet (no summary appended, not yet injected) is removed only past 7 days, so another session's pre cannot delete an idle session's checkpoint before its deferred compaction is used (nexus-ct9sv); used checkpoints, archives, `<session>.injected` sidecars and temp files are removed past 48 h. Never vetoes: it exits 0 on every path, because a veto on the context-limit recovery path fails the request and only defers the compaction. The command is given a time budget, a deadline and checkpoint mode through its environment (`NX_CONTINUATION_BUDGET_S`, `NX_CONTINUATION_DEADLINE`, `NX_CONTINUATION_FOR=checkpoint`, and `PYTHONUNBUFFERED=1`; an older `nx` ignores the first three and, line-buffering its own stdout, still delivers what it printed before the kill). A timeout (25 s) keeps the sections that arrived and names the ones that did not; a missing `nx` leaves a checkpoint with the error line; errors go to `<config>/logs/hook.log`, and the PreCompact probe line there records the load, the command's startup and wall time, the time it was given, its per-section timings and each command it ran with its exit code. After the file is written it also puts the resume pointer in identity scratch (the `SessionEnd` row below), with what is left of 38 s into the hook, and skips it past 36 s. The count of work not yet landed is measured against the project's `integration_branch` when its `.nexus/project.json` sets one, else `origin/HEAD`, then `origin/main`, then `origin/master` |
| `PostCompact` (`manual\|auto`) | `hooks/scripts/compact_checkpoint.py post` | Append the compact summary to the same file and log one INFO line to `hook.log` when the summary names none of the session's board title, the checkpoint path or a bead id from the checkpoint. A checkpoint that already carries a summary, or whose own `written:` stamp is missing or older than 7 days (pre did not run for this compaction), is archived and replaced by a stub, never appended to or refreshed. Pairing is by use, not age, so a summary used later than it was made (the changelog's deferred idle case; in one measured CLI run, an idle compaction ran pre, inject and post inside 20 s) still finds its checkpoint (nexus-702gy). No decision output |
| `SessionStart` (matcher `compact`) | `hooks/scripts/compact_checkpoint.py inject` | A separate group from the seven-verb one above. Emits this session's checkpoint as `additionalContext` (capped near 8 KB, recent commits cut first, the board entry last), an intro that states the checkpoint's age and trigger, and a line naming the full file; past ten minutes the intro adds that the checkpoint may predate this compaction and the state may have changed, or, when the payload carries `precomputed: true`, that the payload marked the summary precomputed (prepared while the session was idle, after the checkpoint was taken). Each verb logs one INFO `probe` line to `hook.log` (verb, payload keys by name, outcome, and the values of `hook_event_name`, `source`, `trigger` and `precomputed` when they are a string or a bool; no other value) so what a client's payload carries is visible. Nothing when none exists for this session id, its own `written:` stamp (not the file's mtime) is missing or older than 7 days (the restore limit, by stamp; the prune is by mtime, see the `PreCompact` row), the file is a stub, or `<session>.injected` holds that stamp (it was already injected; inject records the stamp there and never rewrites the checkpoint, since inject may run before post (it did in the live runs measured)). Reads one file and writes the sidecar: no network, no `nx` call. Its 35 s timeout is the cold-start allowance every SessionStart entry carries plus its own work |
| `SessionEnd` (matcher `clear`) | `hooks/scripts/compact_checkpoint.py end` | The resume pointer for a `/clear` in a session that never compacted (RDR-253 Step 6): reads the session's board entry and worktree, then puts one line tagged `resume-pointer` (thread, worktree, state, waiting_on; at most 1 KB) in the identity scratch scope, deleting the earlier pointers only after the put worked. SessionStart on `clear` prints the newest one (the guidance verb, not this script). No checkpoint file and no continuation call; a failed write logs one line to `hook.log` and writes nothing else; it never exits non-zero. Its 15 s timeout covers a 6 s board read, the worktree lookup and a 6 s write budget |
| `PreToolUse` (`Bash`) | `hooks/scripts/routing/subagent_git_write_requires_orchestrator.py` | Subagent git writes: by default a short deny list (force pushes, `branch -D`, reflog and gc pruning, hook-path and global config writes, discarding uncommitted work), and a subagent may commit, add, push, rebase and merge. `subagent_git` has one value, `seatbelt`; the `strict` and `target` modes were removed, and a file that still says one gets a settings problem (`nx settings check`) and the seatbelt. `~/.config/nexus/remote-test-hosts` has no effect any more |
| `PreToolUse` (`Bash`) | `hooks/scripts/routing/credential_print_guard.py` | Deny commands that would reveal a Claude credential: a keychain read, a `.credentials.json` read, naming a protected token variable, or reading another process's environment (RDR-219 Gap 2, no escape). A project's `credential_helper` text is added after the refusal, labelled as the project's; with none set the deny says to ask your operator |
| `PreToolUse` (`Bash`, `Edit`, `Write`, `MultiEdit`) | `hooks/scripts/routing/destructive_action_advice.py` | Advise (never deny) before an action that destroys shared state: a pattern kill, a bulk or output-hiding `git branch -D`, `git stash` with more than one worktree, a background job piped into `tail`/`head`/`grep`, a whole-disk recursive scan, a glob delete under a shared temp root, a hand-run hook verb without a scratch HOME, an edit of a shell script a live shell is running (nexus-qo7ie.36). One table-driven hook. A row denies instead of advising only when `advice_block` (the project's file or yours) lists its id; the ids are in [docs/settings.md](https://github.com/Hellblazer/nexus/blob/main/docs/settings.md) |
| `SubagentStart` | `hook_subagent_start` | Inject inherited context (active bead, session, MCP priority) into spawned subagents, with the search-scope row and the four implementer brief questions. Settings add to it: a project's `preflight` adds the Preflight row for a worktree dispatch, and `brief_questions` (project's, then yours, at most 3 in total) follow the four, each under a label naming its file; in a project with an RDR directory each is cut to 100 bytes to make room for the RDR facts line |
| `SubagentStart` | `hook_subagent_rules` | Give a starting subagent of a type the project lists the project's rules file: `subagent_rules` names the file (a path in the repository) and `subagent_rules_agents` the agent types. A second `SubagentStart` string, so the file has the whole per-string cap; the file is read from the checkout the agent starts in, cleaned, and injected only when it is at most 8,000 characters and its emitted JSON, written escaped as ASCII, is at most 9,900, under a label naming the file and the checkout. A refused value, a missing, unreadable or empty file and an oversize file each give one line saying so. Listing a type also swaps the relay table in its start-up context (`hook_subagent_start`) for the agent protocol block, as every `conexus:` type already has. With neither key set it adds nothing |
| `SubagentStop` (matcher `.+`) | `hooks/scripts/nx_hook_shim.py subagent-stop-t1-nudge` | When a named agent stops and its own transcript shows no successful T1 put (an MCP `scratch` call with `action=put`, or a Bash `nx scratch put`), return `additionalContext` that gives the agent one more turn with a one-sentence request to write its findings to T1. Every agent type is nudged: `conexus:` agents and any other (Claude Code's built-ins, another plugin's, a project's own). `t1_nudge: false` in `conexus.json` turns the reminder off for all of them. The dispatch record sent to your engine is governed by `telemetry` alone, which is off by default (nexus-sby49.3). A warning, not a veto: no `decision` key. Silent on the stop that follows its own nudge (`stop_hook_active`), when the transcript is missing or unparseable, and for harness-internal stops with no `agent_type`, which the `.+` matcher never spawns it for (nexus-mtheb.3) |
| `Stop` | `hooks/scripts/stop_wake_guard.py` | Continue a turn once when its closing text promises work that nothing will wake: a CI or run wait, a promise to check or do something later, or a timed step, while `background_tasks` and `session_crons` are both empty and `stop_hook_active` is false. Clauses where the user is the actor, a peer, mailbox, notification or restart is the wake, or that report past tense are dropped first. Returns `hookSpecificOutput.additionalContext` once, which continues the turn without the "Stop hook error" notice a `decision: block` shows (the text quotes the sentence and says to arm a Monitor, a background Bash until-loop, ScheduleWakeup or CronCreate, or to say who the wake is); logs every decision to `hook.log`; fails open. Only the last 600 characters are read, and a message whose last sentence addresses the user, or waits on an approval, is allowed whole. A CI wait names the project's `ci_wait` command when its `.nexus/project.json` sets one (labelled as the project's), and the generic wake mechanisms otherwise. A missing or non-list `background_tasks`/`session_crons` allows the stop. `NX_STOP_WAKE_GUARD=0` turns it off; set it in the environment of any scripted `claude -p` run that loads this plugin (a run with `--setting-sources ""` loads no plugin and needs nothing), because a one-shot run's final message would otherwise become the continuation (nexus-4cgop) |
| `PreToolUse` (`mcp__plugin_conexus_.*`) | `hooks/scripts/nx_hook_shim.py auto-approve` | Auto-approve nexus and nexus-catalog MCP tool calls. Registered on `PreToolUse` only: a `PermissionRequest` answer overrides a user's own `ask` rule and a `PreToolUse` answer does not (measured on Claude Code 2.1.332) |

**Why some rows are `nx-hook <verb>` and others are `hook_<name>`.** A
hook that returns a VERDICT — a `permissionDecision`, a `behavior`, a
stop `decision` — belongs on the command tier, because an `mcp_tool`
hook cannot return one. Claude Code names four hook types that carry a
decision (`prompt`, `agent`, `command`, `http`) and `mcp_tool` is not
among them; its output is read for context. The deciding hook
(`auto-approve`) was wired as `mcp_tool` in conexus 7.55.0 and was inert
for that release (so was the bd-close gate, since deleted, which let an
unreviewed `bd close` through while returning a correct deny to anything
that called it directly). It is still registered on both tiers, because
the verdict is useful as data; only the command tier is wired. `nexus.mcp.hooks.DECIDING_HOOKS` is the list, and
[`test_deciding_hooks_are_command_tier.py`](https://github.com/Hellblazer/nexus/blob/main/tests/test_deciding_hooks_are_command_tier.py) refuses a `hooks.json`
that moves any of them back.

## Slash Commands

**Agent commands** (`/command → agent`):
- `/conexus:research` → deep-research-synthesizer
- `/conexus:create-plan` → strategic-planner
- `/conexus:analyze-code` → codebase-deep-analyzer
- `/conexus:review-code` → code-review-expert
- `/conexus:test-validate` → test-validator
- `/conexus:implement` → developer
- `/conexus:debug` → debugger
- `/conexus:architecture` → architect-planner
- `/conexus:deep-analysis` → deep-analyst
- `/conexus:substantive-critique` → substantive-critic

`/conexus:architecture`, `/conexus:deep-analysis`, `/conexus:substantive-critique`,
`/conexus:phase-review-gate`, and `/conexus:upgrade` are now served solely by the
same-named skill — nexus-cnzei.4 deleted the redundant `commands/*.md` wrapper
for each (it duplicated the skill's own relay and had drifted into a
self-referential "invoke the X skill" loop). The bash-preamble context these
commands used to inject is not replaced; the skill's own MCP-tool
project-context calls cover the same ground.

**MCP-tool pointers** (RDR-080 — dispatch the named MCP tool directly). Some
are commands (`commands/*.md`) and some are skills
(`skills/*/SKILL.md`); Claude Code spells both `/conexus:<name>`, so
the invocation reads the same and the surface is marked per line below:
- `nx_answer` (MCP tool, no skill or command since nexus-dg7i6.6) — multi-step retrieval
- `/conexus:knowledge-tidying` (skill) → `nx_tidy` *(was → knowledge-tidier agent; command `/conexus:knowledge-tidy` merged into this skill at nexus-cnzei.4)*
- `/conexus:plan-audit` (command) → `nx_plan_audit` *(was → plan-auditor agent)*
- `/conexus:enrich-plan` (skill) → `nx_enrich_beads` *(was → plan-enricher agent)*
- `/conexus:pdf-process` (command) → `nx index pdf` CLI *(was → pdf-chromadb-processor agent)*

**Utility commands** (no agent dispatch, no MCP call — direct local action):
- `/conexus:continuation [topic]` — write a handoff document under `<nexus config>/continuations/<identity>/` (mode 0600) capturing branch, in-progress beads, open PRs, and active T2 memory. Use at session close. The chat reply is one `cat <path>` line to paste after `/clear`.
- `/conexus:nx-preflight` — verify conexus plugin dependencies (CLI, doctor, beads).
- `/conexus:setup` — set up Nexus through the nexus server's `setup` and `setup_status` tools: show what is missing, ask, then install the CLI and a service in the background. It has no `nx` shell line, because it must work where `nx` does not exist.

**RDR commands**: `/conexus:rdr-create`, `/conexus:rdr-list`, `/conexus:rdr-show`, `/conexus:rdr-research`, `/conexus:rdr-gate`, `/conexus:rdr-accept`, `/conexus:rdr-close`, `/conexus:rdr-audit`, `/conexus:rdr-fix`. Four of these
(`rdr-gate`, `rdr-accept`, `rdr-audit`, `rdr-fix`) pair a `commands/*.md` file with a distinctly-named
`*-checklist` skill (`rdr-gate-checklist`, `rdr-accept-checklist`, `rdr-audit-checklist`, `rdr-fix-checklist`).
The names don't collide, so `_KNOWN_COMMAND_SKILL_COLLISIONS` in [`test_plugin_structure.py`](https://github.com/Hellblazer/nexus/blob/main/tests/test_plugin_structure.py) stays
empty. `rdr-list` is command-only (its skill depended on the command's own bash-injected data and was
deleted at nexus-cnzei.4); `rdr-create`/`rdr-close`/`rdr-research`/`rdr-show` are skill-only (the redundant
command was deleted at nexus-cnzei.4).


## MCP Servers

The plugin ships `.mcp.json` which Claude Code picks up automatically on install:

| Server | Purpose | Tools |
|--------|---------|-------|
| `nexus` | Retrieval + storage (core) | 50 tools — see below |
| `nexus-catalog` | Catalog access (RDR-062) | `search`, `show`, `list`, `register`, `update`, `link`, `links`, `link_query`, `resolve`, `stats` |
| `sequential-thinking` | Compaction-resilient reasoning chains | `sequentialthinking` |

### `nexus` MCP tool catalog (50 tools)

| Category | Tools |
|----------|-------|
| Retrieval (T3) | `search`, `query`, `store_put`, `store_get`, `store_get_many`, `store_list` |
| Scoped search (RDR-156, service mode) | `search_metadata_scoped`, `search_topic_scoped`, `search_graph_hop`, `search_aspect_scoped` |
| Memory (T2) | `memory_put`, `memory_get`, `memory_search`, `memory_delete`, `memory_consolidate` |
| Scratch (T1) | `scratch`, `scratch_manage` |
| Collections | `collection_list` |
| Plans (RDR-078) | `answer_plan_save`, `answer_plan_search`, `answer_plan_delete`, `traverse`; the old `plan_save`, `plan_search` and `plan_delete` work as deprecated aliases for one more client release |
| Procedures (RDR-240) | `procedure_run` |
| Tuple space (RDR-205/206/211/213) | `tuple_out`, `tuple_rd`, `tuple_in`, `tuple_ack`, `tuple_nack`, `tuple_renew`, `tuple_release`, `tuple_registry`, `tuple_list`, `tuple_stats`, `tuple_subscribe`, `tuple_unsubscribe`, `tuple_subscriptions`, `mailbox_send`, `mailbox_peek` |
| Operators (RDR-079/088/093) | none on the MCP surface (nexus-ivi4s): `summarize`, `extract`, `rank`, `compare`, `generate`, `filter`, `groupby`, `aggregate`, `check`, `verify` run as plan steps inside `nx_answer` |
| Orchestration (RDR-080) | `nx_answer`, `nx_answer_report`, `nx_tidy`, `nx_enrich_beads`, `nx_plan_audit` |
| Admin | `daemon_uninstall` |
| Setup (RDR-228) | `setup`, `setup_status` |
| Session context | `brief` (your startup note; the same text as `nx brief me`) |

**`nx_answer`** is the retrieval entry point for multi-step questions.
It matches a saved plan from the library, runs it, and falls through to an
inline planner on a miss (the matcher and runner are inside `nx_answer`, not
separate tools).  See
[`docs/querying-guide.md`](https://github.com/Hellblazer/nexus/blob/main/docs/querying-guide.md) for the pattern.

### Nexus MCP Servers (`nx-mcp`, `nx-mcp-catalog`)

The nexus core server exposes 50 MCP tools and the nexus-catalog server exposes 10 catalog tools, 60 tools an agent calls. Some functions are Python-only, not tools, including the 10 operators that `nx_answer` plans run. The core server also registers 3 internal `hook_*` tools that the plugin's own hooks call; they are not for agents. These give agents direct access to all three storage tiers and the catalog without requiring Bash. This eliminates failures in background agents and restricted permission contexts where Bash is unavailable.

**Pagination**: `search`, `store_list`, and `memory_search` return paged results. Pass `offset=N` for subsequent pages. Response footer: `--- showing X-Y of Z. next: offset=N` or `(end)`.

**Tool names** follow Claude Code's naming convention: `mcp__plugin_conexus_nexus__<tool_name>` for core tools, `mcp__plugin_conexus_nexus-catalog__<tool_name>` for catalog tools.

**Resource management**:
- T1 and T3 use thread-safe lazy singletons (expensive to initialize, reused across the session)
- T2 uses per-call context managers (`T2Database`, HTTP client to the engine's Postgres; the SQLite-backed version retired at RDR-158 P4)
- A failed call returns an MCP error result (`isError: true`) carrying the tool's `Error: ...` text or `{"error": ...}` JSON (nexus-6b6hq); the `hook_*` tools fail open instead

**Agent frontmatter**: Agents do NOT declare a `tools:` field — Claude Code has a confirmed bug (GitHub #13605, #21560, #25200) where explicit `tools:` in plugin-defined agents filters out MCP tools. Agents inherit all tools from the parent session. The `PreToolUse` auto-approve hook provides runtime enforcement. Agent body text references MCP tool syntax (not CLI commands). See RDR-035.

**Human CLI**: The `nx` CLI remains the primary interface for human users. All `docs/` documentation uses CLI syntax. The MCP server is transparent to human workflows.

### Sequential Thinking

No separate install required. The server is `mcp/sequential_thinking.py` in this plugin, a standard-library Python port of `@modelcontextprotocol/server-sequential-thinking` (same tool name and parameters), started with `uv tool run`. Node.js is not needed (nexus-f9bgu).

## Key Concepts

### Agent Relay Format

When skills delegate to agents, they use a standardized relay format defined in `resources/agent-shared/RELAY_TEMPLATE.md`:

```markdown
## Relay: {agent-name}

**Task**: [1-2 sentence summary]
**Bead**: [ID] (status: [status]), [tracking id], or 'none'

### Input Artifacts
- nx store: [document titles or "none"]
- nx memory: [project/title path or "none"]
- Files: [key files or "none"]

### Deliverable
[What the agent should produce]

### Quality Criteria
- [ ] Criterion 1
- [ ] Criterion 2
```

### Storage Naming Conventions

- **T3 store titles**: hyphens — `decision-cache-strategy`, `research-auth-patterns`
- **T2 memory projects**: `{repo}` (general notes), `{repo}_rdr` (RDR metadata), `{repo}_knowledge` (findings)
- **Bead IDs**: managed by `bd` CLI

### Permission Auto-Approval

The plugin's auto-approve hook (`PreToolUse`, matcher `mcp__plugin_conexus_.*`) approves an explicit allowlist of tool names
([`auto_approve.py`](https://github.com/Hellblazer/nexus/blob/main/src/nexus/hooks/auto_approve.py), one name per line so each grant shows in a diff):

- **nexus MCP tools**: every core tool except `daemon_uninstall`, `setup` and `setup_status`, which keep the application's own prompt
- **nexus-catalog tools**: all ten
- **sequential thinking**: `mcp__plugin_conexus_sequential-thinking__sequentialthinking`
- **hook tools**: `hook_auto_approve`, `hook_subagent_start` and `hook_subagent_rules`, by name

No plugin hook approves or denies a Bash command by allowlist. The Bash hooks are guards: the subagent git-write guard and the credential-print guard deny, and the destructive-action hook only advises.
