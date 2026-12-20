Part 2 of 2 of rdr-audit-checklist
This part ends with the line `End of skill rdr-audit-checklist`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

## Management Subcommands

Three management subcommands let users and agents inspect scheduled audits from inside Codex without shelling out to OS primitives manually. They read triggers a user installed by hand (a launchd job named `com.nexus.rdr-audit.<project>.90d` or a cron line containing `rdr-audit`);  nothing in the plugin or the CLI creates one, so on most machines `list` prints `No audits scheduled`. Invoked as the first positional argument: `$conexus:rdr-audit list`, `$conexus:rdr-audit status <project>`, etc. If the first token is not one of the reserved subcommand words, the argument is treated as a project name and the skill routes to the default audit-dispatch flow instead.

### Safety Split (core user-protection invariant)

All three subcommands are **read-only**: `list`, `status`, `history`
- Safe to invoke from any session — interactive, headless `codex exec`
- The skill body **must not modify OS state** — no file writes, no process spawns, no `launchctl load`, no `crontab -e`
- The skill body **must not modify T2 state** — no `memory_put`, no `memory_delete`, no mutation of any T2 record
- Invariant verification approach: a session snapshot of OS state (`launchctl list` + `crontab -l`) and T2 state (`memory_get(project="rdr_process", title="")`, which lists all entries) taken before and after a read-only invocation should be byte-identical

### `list` (read-only)

Enumerate all scheduled rdr-audit triggers on the local machine across both macOS launchd and Linux cron.

Behavior:
1. Shell out: `launchctl list | grep rdr-audit` (macOS) — capture the matching lines
2. Shell out: `crontab -l 2>/dev/null | grep rdr-audit` (Linux) — capture matching lines
3. Parse both outputs, aggregate into a single table
4. Format as markdown table with columns: `project`, `platform` (launchd/cron), `schedule expression`, `next-fire timestamp` (when available)
5. If both shell-outs return empty: print `No audits scheduled` and exit 0

This subcommand calls **only** the two read commands above. It does **not** call `launchctl load`, `launchctl unload`, `crontab -e`, or any write-variant command. It does **not** touch T2 at all.

### `status <project>` (read-only)

Show next-fire time + last-run outcome for a specific project's audit.

Behavior:
1. Parse `launchctl print com.nexus.rdr-audit.<project>.90d` (macOS) OR parse the matching `crontab -l` line (Linux) to extract the next-fire timestamp. If neither finds a trigger, the subcommand reports `No audit scheduled for <project>` and exits 0.
2. `mcp__nexus__memory_search(project="rdr_process", query="audit-<project>")` — find the most recent entry
3. `mcp__nexus__memory_get(project="rdr_process", title=<found title>)` — read the last-run content
4. Extract the verdict category, rate, confidence, and drift distribution from the T2 record
5. Display side-by-side:
   ```
   Project: <project>
   Scheduled: <platform> — next fire <timestamp>
   Last run:  <date> — <verdict> — <rate> — <confidence>
   Drift:     <distribution>
   ```

Read-only: no `memory_put`, no `launchctl load`, no crontab edit, no file writes. T2 reads via `memory_search` and `memory_get` only. OS reads via `launchctl print` or `crontab -l` only.

### `history <project>` (read-only)

List the last N audit findings for a project from T2.

Behavior:
1. `mcp__nexus__memory_search(project="rdr_process", query="audit-<project>")` — enumerate matching entries
2. Take the most recent **N entries** (default N=5; accept `--count N` override)
3. For each: `memory_get` the entry content
4. Display a compact list: date, verdict, rate, confidence, drift distribution, T2 id

Read-only: exclusively T2 `memory_search` + `memory_get`. No OS interaction. No T2 writes.

### Subcommand-to-project-name disambiguation

The first positional argument may be either a reserved subcommand word or a project name. Rule: check the reserved subcommand set first (`list`, `status`, `history`) — if the first token matches any of these exactly, route to the named subcommand. Otherwise treat the first token as a project-name argument and route to the default audit-dispatch flow. This prevents a project literally named `list` from being hijacked to the listing subcommand (the user can use `$conexus:rdr-audit <full-qualified-name>` or rename the project).

## Persistence Ownership (Phase 1b finding)

The skill body MUST own the `memory_put` step, not the subagent. This is an invariant from Phase 1b:

- 3/3 spike runs dispatched the deep-research-synthesizer agent with explicit instructions to call `memory_put` on their findings
- 3/3 runs returned audit output and reported "Findings stored" in their return value
- 0/3 runs actually called `memory_put` — all records had to be persisted by the main session after the dispatch

The root cause is not diagnosed (could be model-level instruction compliance, could be tool routing in subagent context, could be a budget ceiling heuristic). The Phase 2 resolution is structural: persistence is a skill-body responsibility. The subagent returns the audit text; the skill body parses it, formats the T2 record, and calls `memory_put` directly. Do NOT rely on the subagent to self-persist under any circumstances.

## Agent Invocation

Use `spawn_agent` with `reasoning_effort: "medium"` and the standardized relay format.
See [${PLUGIN_ROOT}/resources/agent-shared/RELAY_TEMPLATE.md](../../resources/agent-shared/RELAY_TEMPLATE.md) for required fields and examples.

```markdown
## Relay: deep-research-synthesizer

**Task**: Execute the canonical audit prompt against `<project>`. Output must conform to the `## Output format (REQUIRED)` section of the prompt (CA-1 structural criteria a-d).
**Bead**: none (or the invoking bead ID if triggered from planning work)

### Input Artifacts
- nx store: none
- nx memory: rdr_process/* (prior audits for this project)
- Files: `${PLUGIN_ROOT}/resources/rdr_process/AUDIT-PROMPT.md` (the canonical prompt; T2 `nexus_rdr/067-canonical-prompt-v1` overrides it when present)
- Files: `<project-worktree>/docs/rdr/post-mortem/*.md` (primary evidence; the skill body substitutes the absolute worktree path into the prompt via the `{project_path}` parameter before dispatch)

### Deliverable
Full audit output conforming to the canonical prompt's output-format contract:
- Sources consulted
- Sampling caveats
- Confirmed incidents in window (with all required fields) OR explicit VERDICT: INCONCLUSIVE block
- Frequency estimate with HIGH/MEDIUM/LOW confidence
- Drift-category distribution
- (Optional) Near-misses
- Recommendation (exactly one of VERIFIED / PARTIALLY VERIFIED / FALSIFIED / INCONCLUSIVE)

### Quality Criteria
- [ ] All four CA-1 structural criteria satisfied (a confirmed-or-inconclusive, b caveats, c frequency+confidence, d drift-category per incident)
- [ ] ≤25 tool calls (budget ceiling from Phase 1b)
- [ ] No unsolicited trailing relay sections ("Next Step", "Recommended Next Step", etc.)
- [ ] Respects the non-delegatable invariant — do NOT attempt to mine session transcripts from within the subagent context
```

**Task body**: embed the full substituted canonical prompt (the shipped `AUDIT-PROMPT.md`, or the T2 override `memory_get(project="nexus_rdr", title="067-canonical-prompt-v1")` when it exists, with `{project}` and `{transcript_excerpts}` filled in) as the task content. The relay envelope above wraps the prompt — the prompt itself is the dispatch payload.

## Success Criteria

- [ ] Target project name derived (git remote → pwd basename → user prompt)
- [ ] T1 link context seeded with the audit RDR's tumbler as the catalog returns it on this install (or skipped when the catalog has none)
- [ ] Main-session transcript pre-step completed (or explicitly skipped via `--no-transcripts` / no transcript directory)
- [ ] Canonical prompt loaded (shipped `AUDIT-PROMPT.md`, or the T2 `nexus_rdr/067-canonical-prompt-v1` override when present) and substituted
- [ ] deep-research-synthesizer dispatched with the substituted prompt
- [ ] Subagent output parsed for verdict category, incident count, confidence, drift distribution
- [ ] Full output persisted by the skill body to T2 `rdr_process/audit-<project>-<YYYY-MM-DD>` permanently (no `ttl`)
- [ ] Compact summary surfaced to the user with T2 record id
- [ ] Discrepancy check against prior audits completed, any contradiction flagged

## Cross-Project Incident Filings

When the audit subagent reads T2 `rdr_process`, it ingests both prior audit outputs and individual incident filings from sibling projects. Sibling projects file cross-project incidents using the template at `${PLUGIN_ROOT}/resources/rdr_process/INCIDENT-TEMPLATE.md` (Phase 3). The template has 6 frontmatter fields (`project`, `rdr`, `incident_date`, `drift_class`, `caught_by`, `outcome`) and 8 required narrative sections covering what was meant, what shipped, the gap, decision point, mechanism, what caught it, cost, and lessons.

Filings land in T2 as `rdr_process/<project>-incident-<slug>` with no `ttl` (permanent). The audit subagent picks them up via `memory_get(project="rdr_process", title="")` (lists all titles) + `memory_search(project="rdr_process", query="<project>")`. The template's `drift_class` enum values exactly match the sub-pattern taxonomy in the canonical prompt, so the subagent can classify filed incidents directly without translation.

See the template file for the full schema and `## How to file` instructions.

## Agent-Specific PRODUCE

Outputs generated across the audit flow:

- **T1 scratch**: link-context entry via scratch tool: action="put", content='{"targets": [...], "source_agent": "deep-research-synthesizer"}', tags="link-context" — seeded before dispatch, consumed by the auto-linker when findings are stored. Also: ephemeral transcript excerpt staging during the pre-step, via scratch tool with tags="rdr-audit-transcripts,session-<project>-<date>".
- **T2 memory** (persisted by the skill body, NOT the subagent): full audit output via memory_put tool: project="rdr_process", title="audit-<project>-<YYYY-MM-DD>", no `ttl` (permanent), tags="rdr-audit,<project>,audit". Includes a `next_expected_fire` timestamp header for Phase 2b `status` subcommand use.
- **T3 knowledge** (deferred to Phase 5): cross-project aggregated audit evidence is out of scope for Phase 2a. Phase 5 may promote accumulated T2 audits to T3 as a project-agnostic pattern library. For Phase 2a, all audit output stays in T2 `rdr_process`.

## Phase 1b Signals Folded In

This skill incorporates six signals surfaced by the audit's first validation spike:

1. **Skill body owns `memory_put`** — subagents do not reliably self-persist (0/3 Phase 1b runs called memory_put despite explicit instruction). Resolved by moving persistence to the skill body.
2. **Transcript-mining fast path** — `--no-transcripts` flag + automatic fast path when no transcript directory exists. Resolves the meta-session noise trap identified in Phase 1b.
3. **No unsolicited trailing sections** — the relay Quality Criteria explicitly forbids trailing "Next Step" blocks (Run 1 emitted one, Runs 2+3 did not after being instructed not to).
4. **≤25 tool budget ceiling** — documented in the relay Quality Criteria and inherited from the canonical prompt's own budget section.
5. **Near-misses section is high-signal** — Run 3 surfaced 3 near-miss catches as positive evidence for the prevention infrastructure. Consider promoting this section from optional to required in a prompt v2.
6. **Output is narrative, not scalar** — LLM classification variance on borderline incidents means the skill surfaces the full subagent output to the user, not a collapsed single-scalar verdict. The compact summary in Step 9 is a pointer to the full T2 record, not a replacement for it.

## v1.2 Code-Verification Gate (2026-04-11)

Two independent CA-1/CA-2 audit runs against nexus produced a false-positive SCOPE-REDUCED verdict on one RDR because 3/4 success-criteria checkboxes were unchecked — but the code had shipped all 4 features (`probe_hit_rate` in t3.py, `search_clusterer.py`, `distance_threshold` in config.py, `hnsw:search_ef` in doctor.py). The audit read RDR text but not code.

**Fix**: the canonical prompt (v1.2) now includes a mandatory **code-verification gate** for any non-CLEAN verdict. Before classifying PARTIAL or SCOPE-REDUCED, the auditor must Grep the project source for key identifiers from the success criteria. If the code ships the feature, the unchecked checkbox is a documentation gap, not a scope gap.

- Budget: ≤3 Grep calls per non-CLEAN candidate (3-9 total for a typical audit)
- The incident block in the output format now requires a `Code-verification result` field for non-CLEAN verdicts
- Method notes updated: "Unchecked success criteria are NOT evidence of non-implementation"


End of skill rdr-audit-checklist
