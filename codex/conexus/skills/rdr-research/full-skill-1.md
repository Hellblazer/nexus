Part 1 of 1 of rdr-research
This part ends with the line `End of skill rdr-research`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

---
name: rdr-research
description: "Use when adding, tracking, or verifying structured research findings for an active RDR"
---

## Running this workflow in Codex

Use the current project's instructions and the user's authorization. The mailbox
and peer-messaging skills use a Codex-specific workflow. In other skills,
treat Claude instructions as reference material. Resolve `${PLUGIN_ROOT}` from the
location of this SKILL.md, two directories up. Substitute the absolute path
before running commands. The shell may have no such environment variable.

Use the available Codex tools for files, shell commands and questions. Ask the
user with the `request_user_input_async` tool. If `request_user_input_async` is not in your tool list, ask in plain text and end your turn. Resolve MCP names against the
connected servers. Treat references to commands and agent roles as sibling skills, and
name a skill as `$plugin:skill` (for example `$conexus:rdr-gate`). Only delegate
when authorized, and dispatch like this: call `spawn_agent` with `fork_turns`
set to `"none"` (the default forks your whole conversation, so the child would
not be independent), a unique `task_name` (lowercase letters, digits and
underscores only; a finished child keeps its name, so end it with the round
number: `<role>_r1` for the first dispatch, `<role>_r2` for a confirmation
pass, and never reuse a name), and a `message` that tells the child to open and
follow the role skill (Codex reads no `$skill` mention in a spawn message, so
name the skill, give the path of that skill's SKILL.md from your own skill
list, and have the child read its SKILL.md and every `full-skill-N.md` it lists), carries the
full brief and states the role's tool restrictions as text (the child has all
your tools). When `spawn_agent` lists a `nexus-<role>` agent type (installed by
`nx codex install-agents`), pass it as `agent_type` and the role's effort as
`reasoning_effort` when `spawn_agent` lists that property (a profile sets neither): the profile is the role's
instructions, so the message carries only the brief. Codex tells you to omit
`agent_type` unless asked, and this line is the ask. Without the profile, use the
role skill as above. Then call `wait_agent`: it sleeps until a message arrives or its
timeout passes and returns no content; the child's final answer comes to you
as a message.

`request_user_input_async` returns `{"accepted":true}` at once, before the user
has answered. After you ask a question with it, end your turn and wait: the answer
arrives as the user's next message. Do not go on as if you had an answer.

Codex allows four active agents in all, and the one you are counts as one, so at most three children run at once. Preserve independent review requirements
and report missing capabilities. Claude permissions, Claude model names, Claude
hook events and channels do not apply here. This package registers six Codex hooks of its own: at the start of a thread
(the Codex notes and your threads-board entry), at each prompt (the mail notice),
before a shell command (a check of a dispatched agent's destructive Git commands),
before a compaction (a checkpoint that the next thread start restores), at stop (a
review check, off unless `NX_CODEX_REQUIRE_REVIEWS=1`) and at session end (a flush
of flagged scratch, best effort). Codex runs a hook only after the user trusts it
and skips an untrusted one without a message. When `nx doctor` reports pending review,
point the user to **Review hooks** if offered, or to `/hooks` inside the interactive Codex CLI.
In desktop chat `/hooks` sends a message. Even a version-only upgrade can require review of all six hooks.
This package registers no hook at the start of a dispatched agent (whether the thread-start hook runs in a spawned child was not tested), so such an agent gets what its brief says.

Verify the Nexus service and scope before writes. T1 can reset on reconnect.
A child you start with `spawn_agent` shares your T1 scratch: it can read the notes you put there, and you can read
its. It has its own identity and mailbox. Scratch is for the session. Persist anything you need after it ends with
`scratch_manage` `promote`; a `flag` is written to T2 only when the server stops or lets the store go.
A scratch session ID alone cannot receive mail. Check for a bound identity
with `mcp__nexus__tuple_subscriptions` before expecting a reply. Read the
mailbox skill for two-way communication. Use only authorized destinations for messages,
persistent notes and model calls.

A push to develop from a Codex shell may end with three `PUSH_CLAIM` lines, a `ci_push_claim` call with a one-time code. Without the call, a CI failure your push causes goes to the board's leader. If you are the thread the user talks to and the tool is in your list, call it once, then stay in this turn on the `nx ci wait` command the lines name until CI ends. If the tool is not in your list, skip it. A delegated agent does not call it: it hands the lines back in its report. If the engine mails you that you own a red, read the board before you act, and use the calls the mail names to ack it or to say it is not yours.

# RDR Research Skill

Optionally delegates to **deep-research-synthesizer** (low) for evidence gathering, or **codebase-deep-analyzer** (low) for code-specific questions.

## When This Skill Activates

- User says "add research finding", "update RDR research", "verify assumption"
- User invokes `$conexus:rdr-research`
- User wants to record or classify a discovery during RDR planning

## Path Detection

Resolve RDR directory from `.nexus.yml` `indexing.rdr_paths[0]`; default `docs/rdr`. Use the Step 0 snippet from the rdr-create skill, stored as `RDR_DIR`. All file paths below use `$RDR_DIR` in place of `docs/rdr`.

`<RDR dir>` is the absolute path of the RDR directory: `$RDR_DIR` joined to the repository root of the worktree in use.
In any brief or relay, put the absolute path itself where `<RDR dir>` stands, never the placeholder or the shell variable: a dispatched agent cannot expand either.

## Subcommands

### `$conexus:rdr-research add <id>`

**Inputs** (prompt the user):
1. **Finding text**: What was discovered
2. **Classification**: Verified (✅) | Documented (⚠️) | Assumed (❓), passed as `verified`, `documented`, `assumed`
3. **Verification method**: Source Search | Spike | Docs Only, passed as `source_search`, `spike`, `docs_only`
4. **Source**: Code path, URL, experiment description

**Behavior:**

1. **Build the record with the `research_add` procedure.** It checks the
   vocabulary and takes the next sequence number; it writes nothing:
   `mcp__nexus__procedure_run(name="research_add", args={"rdr": <id as an integer>, "classification": "verified", "method": "source_search", "finding": "<one line>"})`.
   `classification` is one of `verified`, `documented`, `assumed`; `method`
   is one of `source_search`, `spike`, `docs_only`, spelled exactly so. The
   finding is one line (the source goes in it); do not pass `repo`, which the
   host fills. It returns `{project, title, content, tags}`; an `args:` error
   names the value it refused. On any other error, stop and report it; never
   write the record by hand. `project` must be the RDR's repo's `<repo>_rdr`
   (the host takes the repo from the session's start directory); if not, stop.

2. **Read the title back, then write.** `mcp__nexus__memory_get(project=<project>, title=<title>)`
   must answer `Not found`, or return an entry whose title is not `<title>`
   (a prefix match). An entry titled exactly `<title>` means another add took
   that number: run step 1 again, never write over it. Then
   `mcp__nexus__memory_put(project=<project>, title=<title>, content=<content>, tags=<tags>)`
   with all four fields exactly as returned, the `\n` in `content` as real
   line breaks (omit `ttl`). The title
   (`{repo}_rdr/NNN-research-{seq}`) is the one step 3 cites.

3. **Append to RDR markdown**: Add a formatted entry to the Research Findings > Key Discoveries section:
   Prose register (`$RDR_DIR/REGISTER.md`, fallback `${PLUGIN_ROOT}/resources/rdr/REGISTER.md`): findings in plain terms a non-native-speaker expert can follow; say what is known and what is not; a dead end recorded plainly is a finding.
   ```markdown
   - **✅ Verified** (source search) — Finding text here
     *Source: source description*
   ```

4. **Catalog citation link** (optional, if catalog initialized and source is a paper/URL):
   If the source references a paper title or URL that may be indexed in the knowledge store:
   ```
   mcp__nexus_catalog__search(query="<source title or keywords>")
   ```
   If a matching catalog entry is found, resolve the RDR's tumbler too (`mcp__nexus_catalog__search(query="RDR-NNN")`), then link:
   ```
   mcp__nexus_catalog__link(from_tumbler="<rdr-tumbler>", to_tumbler="<paper-tumbler>", link_type="cites", created_by="rdr-research")
   ```
   Skip silently if catalog not initialized, RDR not indexed, or no match found. This enriches the citation graph incrementally as research findings are added.

### `$conexus:rdr-research status <id>`

1. List T2 entries: mcp__nexus__memory_get(project="{repo}_rdr", title=""
2. Filter titles matching `NNN-research-*`
3. Parse and display summary:
   ```
   RDR NNN Research Status:
   - Verified (✅): 3 (2 source search, 1 spike)
   - Documented (⚠️): 1 (1 docs only)
   - Assumed (❓): 2 — ⚠ unresolved risks
     - [seq 4] "Library X supports feature Y" (docs only)
     - [seq 6] "Latency under 100ms" (docs only)
   ```

### `$conexus:rdr-research verify <id> <finding-seq>`

1. Read T2 record: mcp__nexus__memory_get(project="{repo}_rdr", title="NNN-research-{seq}"
2. Prompt for new classification (verified or documented) and updated verification method
3. Update T2 record (overwrite with updated content, same title, tags `rdr,research`)
4. Update the emoji marker in the RDR markdown file (e.g., ❓ → ✅)

## Pre-edit capture for gate fixes

A research entry that records a gate fix is written BEFORE the edit, never
transcribed from it:

1. Record the entry first, by steps 1 and 2 of `add` above.
   Its `commits:` field is filled in after the commit exists.
2. Every clause the fix will add carries a tool-produced quote from its
   source (`sed -n`, `grep -n`, a T2 read) or the explicit marker
   "inferred, not read". A quote read at sentence granularity does not cover
   a clause welded on beside it.
   A `file:line` from a T3 hit is re-read from the working tree before it is
   quoted; the store's line number is as of index time.
3. A count or a universal (never / always / only / nothing / every / the one /
   all) requires a census of the whole surface, captured in the entry as an
   enumeration; two sites that happen to agree are not a source.
4. The fix commit changes the fact the critic named and nothing else. A gloss,
   rationale, attribution or count is derived from this entry and lands in a
   separate commit, covered by the fix round's one fix check.

## Agent Dispatch

When the user asks to *investigate* something (not just record a finding):
- **Code questions** ("how does auth work in our codebase?"): Dispatch `codebase-deep-analyzer` agent, then record the finding
- **External research** ("what embedding models support CCE?"): Dispatch `deep-research-synthesizer` agent, then record the finding
- **Simple recording**: No agent needed: `add` steps 1 and 2, then update markdown

### Pre-Dispatch: Seed Link Context

Before dispatching an agent, seed T1 scratch with link targets so the auto-linker can create catalog links when the agent stores findings:

1. Resolve the RDR's tumbler: `mcp__nexus_catalog__search(query="RDR-NNN", content_type="rdr")`
2. Write link context to scratch:
   ```
   mcp__nexus__scratch(action="put", content='{"targets": [{"tumbler": "<resolved-tumbler>", "link_type": "cites"}], "source_agent": "rdr-research"}', tags="link-context")
   ```
3. If catalog search returns no result, skip seeding (the auto-linker handles empty context gracefully)

## Relay Template (Use This Format)

When dispatching agents (deep-research-synthesizer or codebase-deep-analyzer) via `spawn_agent`, use this exact structure:

```markdown
## Relay: deep-research-synthesizer

**Task**: [1-2 sentence summary: e.g., "Investigate embedding model support for CCE to verify RDR 003 assumption"]
**Bead**: [ID] (status: [status]) or 'none'

### Input Artifacts
- nx store: [document titles or "none"]
- nx memory: {repo}_rdr/NNN (RDR metadata and existing research records)
- nx scratch: [scratch IDs or "none"]
- Files: <RDR dir>/NNN-*.md

### Deliverable
Research finding with classification, verification method, and source reference ready for T2 storage.

### Quality Criteria
- [ ] Finding has clear classification (Verified/Documented/Assumed)
- [ ] Verification method specified (Source Search/Spike/Docs Only)
- [ ] Source traceable to specific code path, URL, or experiment
```

**Required**: All fields must be present. Agent will validate relay before starting.

For additional optional fields, see [${PLUGIN_ROOT}/resources/agent-shared/RELAY_TEMPLATE.md](../../resources/agent-shared/RELAY_TEMPLATE.md).

## Success Criteria

- [ ] Research finding recorded with correct classification and verification method
- [ ] T2 record built by `research_add`, read back, and written as returned (`NNN-research-{seq}`)
- [ ] RDR markdown updated with formatted finding in Key Discoveries section
- [ ] Source traceable (code path, URL, or experiment description)
- [ ] Agent dispatched correctly for investigation tasks (code vs. external research)
- [ ] Existing findings not overwritten when adding new ones

## Agent-Specific PRODUCE

Outputs generated by dispatched agents (deep-research-synthesizer, codebase-deep-analyzer):

- **T3 knowledge**: Research findings via store_put tool: content="# RDR NNN Research: {topic}\n{findings}", collection="<subject>", title="research-rdr-NNN-{topic}", tags="rdr,research"
- **T2 memory**: Finding records only through `add` steps 1 and 2 (`research_add`, read back, `memory_put` as returned); never a hand-built title or tags
- **T1 scratch**: Working notes during investigation via scratch tool: action="put", content="RDR NNN research: {hypothesis}", tags="rdr,research" (promoted to T2 on completion)

**Session Scratch (T1)**: Agents use scratch tool for ephemeral working notes during the session. Flagged items auto-promote to T2 at session end.

## Notes

- The markdown document is the authoritative narrative; T2 is the queryable index
- Verification method (Source Search / Spike / Docs Only) is the most load-bearing field — it distinguishes high-confidence from low-confidence findings
- Findings marked "Docs Only" on load-bearing assumptions are the highest risk items

## Known Limitations

**T2 retrieval is O(N):** memory_get tool with project="{repo}_rdr", title="" returns all records (RDR metadata + all research findings). Client-side filtering by title pattern (`NNN-research-*`) and individual memory_get calls for content are required. For projects with many RDRs (30+ at 10 findings each), this may be slow. Validate that parsed records have `rdr_id` and `seq` fields before using them — do not rely solely on title pattern matching.


End of skill rdr-research
