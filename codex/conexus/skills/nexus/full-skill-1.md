Part 1 of 1 of nexus
This part ends with the line `End of skill nexus`. If this output begins with `Warning: truncated output`, or does not end with that line, it was cut: stop, and read the file again in line ranges.

---
name: nexus
description: "Use when running nx commands for search, memory, knowledge storage, or indexing — or when unsure which nx subcommand to use"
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

# Nexus Quick Reference

## Storage Tiers

| Tier | Scope | MCP Tools | Use For |
|------|-------|-----------|---------|
| T1 | Session | `scratch`, `scratch_manage` | Hypotheses, interim findings, checkpoints |
| T2 | Persistent | `memory_put`, `memory_get`, `memory_search` | Cross-session state, agent relay notes |
| T3 | Permanent | `search`, `store_put`, `store_list` | Validated findings, decisions, patterns |

## Where a note goes

| Put it in | When it is |
|---|---|
| T2 `identity/<id>` | this seat's own standing context (open questions, recurring commands, what it owns). Seats only |
| T2 `{repo}` | a fact other sessions need |
| memory files | the user's own standing rules |
| threads board | the public cross-session view |

Write yours: `memory_put(project="identity/<id>", ...)`, `<id>` from `nx identity show`.

## Common Operations

```
# Analytical answer — plan-match-first, falls through to inline planner on miss
mcp__nexus__nx_answer(question="how does plan matching work"                  # primary front door
mcp__nexus__nx_answer(question="...", dimensions={"verb":"research"}          # pin a verb for the matcher
mcp__nexus__nx_answer(question="...", scope="1.2"                             # catalog subtree: filters query and search_metadata_scoped steps; a search step runs unscoped and the answer says so

# Search (chunk-level) / query (document-level)
mcp__nexus__search(query="query"                          # semantic search across T3
mcp__nexus__search(query="query", corpus="code"           # code only
mcp__nexus__search(query="query", structured=True         # returns {ids, tumblers, distances, collections}
mcp__nexus__query(question="...", corpus="knowledge", follow_links="cites"    # catalog-aware, document-level

# Batch hydrate chunks past the 300-record read cap (MAX_QUERY_RESULTS)
mcp__nexus__store_get_many(ids=["id1","id2","id3"], collections="knowledge__art-1-1__voyage-context-3__v1"
mcp__nexus__store_get_many(ids="id1,id2", collections="rdr__nexus-1-1__voyage-context-3__v1", structured=True

# Walk the catalog link graph (depth capped at 3 — SC-4)
mcp__nexus__traverse(seeds=["1.1.635"], link_types=["implements","cites"], depth=2
mcp__nexus__traverse(seeds="1.1.635", purpose="find-implementations"          # link_types XOR purpose

# Analytical operators (summarize, extract, rank, compare, generate, filter, check, verify, groupby,
# aggregate) are NOT MCP tools: they run as plan steps inside nx_answer, each a headless LLM subprocess (it needs the `claude` CLI on PATH or `anthropic_api_key` set in Nexus config; with neither, `nx_answer` plan steps fail with "no LLM backend is available")
mcp__nexus__nx_answer(question="rank these approaches by relevance to X"   # plan-matched; operator steps run server-side

# Background hygiene — call and let run (headless LLM subprocesses); each requires real args
mcp__nexus__nx_tidy(topic="embedding quotas", collection="<subject>")   # read-only T3 consolidation report for one collection
mcp__nexus__nx_enrich_beads(bead_description="<title + description>")  # enriches ONE bead's description
mcp__nexus__nx_plan_audit(plan_json='{"steps": [...]}')                # audits ONE plan against the codebase

# Memory (T2)
mcp__nexus__memory_put(content="content", project="{repo}", title="file.md", ttl=None)   # ttl=None (or omit) for a record of record: permanent; pass ttl=N (days) for a session finding that should expire
mcp__nexus__memory_get(project="{repo}", title="file.md"       # exact-then-unique-prefix match
mcp__nexus__memory_search(query="query", project="{repo}"

# Knowledge (T3)
mcp__nexus__store_put(content="content", collection="<subject>", title="title", tags="tag", agent="<your-role>"
mcp__nexus__store_list(collection="<subject>"

# Scratch (T1)
mcp__nexus__scratch(action="put", content="working note"
mcp__nexus__scratch_manage(action="flag", entry_id="<id>"       # auto-promote to T2 at session end

# Answer-plan library (T2)
mcp__nexus__answer_plan_search(query="retrieval"                       # find reusable plans
mcp__nexus__answer_plan_save(query="...", plan_json="{...}", verb="research", answer_kind="synthesis", project="..."  # persist a reusable RETRIEVAL plan (verb and answer_kind REQUIRED, unknown allowed; impl-plans -> beads/T2)
```

## When to reach for each

- **`nx_answer`** — only when the answer must be reduced from many documents (cross-corpus synthesis, ranking/comparing, RDR research); p50 80s, p95 217s, can time out at 300s. Not for file:line, single-fact, or already-in-T2 questions — use `search`/`query` (seconds; mean ~8s, tail to ~45s). Plan-match-first; falls through to inline planner on miss.
- **`search` vs `query`** — `search` returns chunks (finest grain), `query` returns documents grouped by source. Use `search` for fragment hunting, `query` for literature scoping + catalog traversal.
- **`traverse`** — walk the typed link graph from known tumblers. `link_types` XOR `purpose`; depth ≤ 3.
- **`store_get_many`** — batch-hydrate chunk IDs from `search(structured=True)` or `traverse`. Safe past the 300-record write cap.
- **Operators** — content transforms; take raw text, return structured JSON. Use after retrieval to summarize/extract/rank/compare/generate.
- **`nx_tidy`** — read-only report on ONE T3 collection (`topic` + `collection` required); does not write. For T2 consolidation use `memory_consolidate` instead. **`nx_enrich_beads`** / **`nx_plan_audit`** — enrich/audit the ONE bead or plan passed in as an argument, not a sweep of beads or the plan library. All three: slow (headless LLM), call and move on.

## Catalog (T3 metadata — document registry + typed link graph)

```
# Search/browse
mcp__nexus_catalog__search(query="schema mappings", author="Fagin", corpus="schema-evolution"
mcp__nexus_catalog__show(tumbler="1.9.14"                    # full entry with links
mcp__nexus_catalog__resolve(owner="1.1", corpus="schema-evolution"  # → collection names
mcp__nexus_catalog__stats                                    # health summary

# Link graph — live documents only (deleted nodes excluded)
mcp__nexus_catalog__links(tumbler="1.9.14", direction="in", link_type="cites", depth=2
  Returns {"nodes": [...], "edges": [...]}

# Link CRUD
mcp__nexus_catalog__link(from_tumbler="1.1.1", to_tumbler="1.2.5", link_type="cites", created_by="user"
  Returns {"from": ..., "to": ..., "type": ..., "created": true/false}

# Admin/audit — includes orphaned links (all links, not just live)
mcp__nexus_catalog__link_query(link_type="cites", created_by="bib_enricher", limit=50
```

**Link types**: `cites` (citation), `implements-heuristic` (legacy), `supersedes`, `quotes`, `relates`, `comments`, `implements` (manual).
**Two graph views**: `mcp__nexus_catalog__links` returns live-document links only. `mcp__nexus_catalog__link_query` returns all links including orphans.
Use catalog for: author queries, citation traversal, provenance chains, corpus-scoped search.
The `nx_answer` MCP tool handles full catalog-aware plan execution.

## Indexing (CLI only — no MCP equivalent)

```bash
nx index repo <path>                 # index repo (classifies into code + docs collections)
```

Run a long `nx` command with its full output going to a log file (`nx ... > run.log 2>&1`) and filter when you read the log, never at launch: `| tail`, `| grep` or `-q` on the command suppresses the progress and error lines the command is there to show, and makes a silent walk look hung, so a duplicate gets stacked on it.

## Collection Naming

Type the bare subject (`distributed-systems`) and let the catalog name the collection; never a model token, version or `__` segment ([rules](https://github.com/Hellblazer/nexus/blob/main/docs/collections.md)). `nx index repo` mints `docs`, `code` and `rdr` collections, rendered `<content_type>__<owner>__<embedding_model>__v<n>`; a NEW `knowledge` subject is labelled `c<id>` by the engine. Existing collections keep their names; a full name is accepted wherever one is read.

## Title Conventions

Use hyphens: `research-{topic}`, `decision-{component}-{name}`, `pattern-{name}`

For full tool reference with all parameters, see [reference.md](./reference.md).


End of skill nexus
