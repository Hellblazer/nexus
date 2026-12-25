# MCP Servers

Nexus ships two MCP servers, bundled in the Claude Code plugin. The Claude Desktop `.mcpb` extension bundles only the first — its manifest's `entry_point` (`mcpb/manifest.json`) is `mcpb/src/bootstrap.py`, a resolve-with-retry wrapper (nexus-r433b) that execs `mcpb/src/server.py`, which in turn runs `nexus.mcp.core:main` — with no `nexus-catalog` process. For setup in Cursor, Codex CLI, Gemini CLI, VS Code and other stdio hosts, see [MCP Hosts](mcp-hosts.md). This page is the **tool catalog** — every tool, on which server, with a one-line purpose.

For **when to use which retrieval interface**, see [Querying Guide](querying-guide.md). For conceptual background, see [Document Catalog](catalog.md) and [Storage Tiers](storage-tiers.md).

## The two servers

| Server | Entry point | Tools | Purpose |
|---|---|---|---|
| `nexus` | `nx-mcp` | 53 | Storage tiers, retrieval, orchestration, diagnostics |
| `nexus-catalog` | `nx-mcp-catalog` | 10 | Document catalog, link graph, tumbler resolution |

The `nexus` and `nexus-catalog` servers register automatically when you install the plugin (`/plugin install conexus@nexus-plugins`). No separate install. The `.mcpb` extension registers only `nexus` — catalog tools (`search`, `link`, etc. on the `nexus-catalog` server) are unavailable in Claude Desktop until the plugin also ships a second `.mcpb` entry.

**Substrate dependency**: since RDR-155, every persistent tier (T2 + T3 storage/retrieval tools) routes through the native nexus-service (`nx daemon service`, Postgres 17 + pgvector), not a ChromaDB daemon. A single `nx init` provisions and starts it and offers to register the OS autostart unit so it survives reboots (RDR-174 collapsed flow). See [Getting Started § Install](getting-started.md#install) for the install walkthrough and [Container Integration](container-integration.md) for the multi-process / multi-host model.

## `nexus` — retrieval + storage (53 tools)

Of the 53 registered tools, 50 are for agents; 3 are internal `hook_*` tools the plugin's own hooks call. Three of the 50 are the deprecated `plan_*` aliases.

Full tool names follow `mcp__plugin_conexus_nexus__<tool>`.

The [Codex host profile](mcp-hosts.md) also offers `mcp__nexus__identity_promote`.
It gives the calling thread's temporary identity a permanent seat name while
preserving its mailbox. The only argument is `name`. This tool is exclusive
to Codex and excluded from the Claude tool counts above.

### Retrieval (T3)

| Tool | Purpose |
|---|---|
| `search` | Semantic chunk search over T3 collections. Supports `topic` for topic-scoped search, `cluster_by="semantic"` for topic grouping, automatic same-topic distance boost. Default mode returns only the ranked text; `structured=True` returns the `{ids, tumblers, distances, hybrid_scores, collections, chunk_collections, chunk_text_hash}` dict instead (nexus-099mn) |
| `query` | Document-level catalog-aware retrieval (scope by `author`, `content_type`, `subtree`, `follow_links`, `depth`). Link-aware + topic-aware ranking |
| `search_metadata_scoped` | Combined-query, requires an HttpVectorClient-backed T3 (every current local or cloud install): catalog-metadata-scoped vector search in one SQL statement (`content_type`, `author`, `year`, `subtree`, chunk-metadata `where`) |
| `search_graph_hop` | Combined-query, requires an HttpVectorClient-backed T3: BFS over `catalog_links` from seed tumblers + vector rank in one statement (`link_type`, `depth` ≤ 3, `direction`); `where` chunk-metadata equality filter applied post-BFS (catalog-012, equality-only — operator syntax rejected loudly) |
| `search_topic_scoped` | Combined-query, requires an HttpVectorClient-backed T3: topic-label-scoped chunk search via `topic_assignments` join |
| `search_aspect_scoped` | Combined-query, requires an HttpVectorClient-backed T3: vector rank + `document_aspects` predicate (`field`, `pattern`, `min_confidence`, chunk-metadata `where`) in one statement — retires a plan's `search` step followed by an aspects `filter` step for selective aspect predicates. Requires the doc's aspects row to carry a non-NULL `doc_id` (backfilled by exact `source_uri` match; legacy rows with no match are excluded, not a bug) |
| `store_put` | Write a document into a T3 collection. Fires post-store hooks: batch chain auto-assigns to nearest topic; document-grain chain enqueues aspect extraction on `knowledge__*` (RDR-089). A note too large for the collection embedding model's token window is written as several chunk pieces under one title instead of being refused or truncated (nexus-spujb). `sensitive=True` marks the document sensitive (RDR-243): one-way, no parameter clears it; refused in cloud mode and on an engine that cannot hold the flag; in local mode a Voyage-embedded collection is not written to, the bge collection of the same subject is, and a live note of the same title already in the Voyage collection is refused (the tool has no `--ack-external-embedder`) |
| `store_get` | Retrieve a document by id from a T3 collection. Reassembles a `store_put`-split note transparently — the caller reads back the whole note, not one piece. By title, a title found in several sibling collections uses the one `collection=` names exactly and lists the others under "Also titled in:" (nexus-xkc4n) |
| `store_get_many` | Batch hydration: given N ids, return N contents (with `missing` for not-found). Handles 300+ ids beyond the per-request 300-record limit. Also reassembles a split note whose piece ids are all passed together |
| `store_list` | Paginate documents in a T3 collection |

### Memory (T2)

| Tool | Purpose |
|---|---|
| `memory_put` | Write a per-project persistent note |
| `memory_get` | Retrieve by `(project, title)` or id. Title resolution is exact-then-prefix; ambiguous prefixes return candidates rather than picking one |
| `memory_search` | PostgreSQL full-text search over T2 memory (SQLite/FTS5 retired — RDR-158 P4) |
| `memory_delete` | Delete a single note |
| `memory_consolidate` | Find overlaps, merge, flag stale entries. See [storage tiers § T2](storage-tiers.md#t2----memory-bank) |

### Scratch (T1)

| Tool | Purpose |
|---|---|
| `scratch` | Put / get / search / list / delete session-scoped entries |
| `scratch_manage` | Flag for promotion, unflag, promote to T2, reconnect after T1 restart |

### Collections + plan library

| Tool | Purpose |
|---|---|
| `collection_list` | List all T3 collections visible to the current credentials |
| `answer_plan_save` | Persist a retrieval plan (TTL-bounded) for `nx_answer` to reuse. Implementation plans go in beads, not here. Formerly `plan_save` |
| `answer_plan_search` | Retrieve cached plans by PostgreSQL full-text search (`ts_rank` relevance). Since 7.27.0 (nexus-vi8fp) an any-lexeme OR fallback fires when the default AND query returns nothing — reachable from this browsing tool only; `plan_match` structurally cannot reach it |
| `answer_plan_delete` | Delete an answer-plan library entry by id (cleanup counterpart to `answer_plan_save`). Formerly `plan_delete` |
| `plan_save`, `plan_search`, `plan_delete` | Deprecated names of the three `answer_plan_*` tools: each works, appends a deprecation line naming its replacement, and is removed one client release after this one |
| `procedure_run` | Run a library procedure (RDR-240, RDR-242): a reviewed Lua script in a sandbox that reads through read-only verbs and returns a JSON value; `name` and `args`. The description lists the shipped procedures with their header summaries; `nx run --list` lists what runs from a checkout's `.nexus/procedures` too, which needs `NX_PROCEDURES_REPO_ROOT=1`. An error comes back as `<kind>: <detail>` |
| `traverse` | Walk the catalog link graph from seed tumblers with typed link filters or a named purpose. Depth capped at 3. Returns `{tumblers, ids, collections}` for downstream retrieval |

### Tuple space (T2, RDR-205, RDR-206)

`nexus.db.t2.http_tuple_store.HttpTupleStore` (`db.tuples`) over the engine's `/v1/tuples`. See [Tuple Space](tuple-space.md) for the full reference and [Tuple Space Walkthroughs](tuple-space-walkthroughs.md) for scenario diagrams.

| Tool | Purpose |
|---|---|
| `tuple_out` | Write a tuple (`out`). Idempotent by construction — the id derives from the template's `id_from` fields only, so a retry lands on the same tuple |
| `tuple_rd` | Non-destructive read (`rd`). A probe when `timeout_s=0` (default); parks up to `timeout_s` seconds when nothing matches. A `timeout_s` above the engine's cap (`NX_TUPLE_TIMEOUT_CAP_SECONDS`, 25 by default) is refused (`TimeoutTooLong`), not clamped, so a longer wait is a loop of parks. Returns dead-lettered rows too. Each row carries `sender_session` (see `mailbox_send`) when the engine reports one |
| `tuple_in` | Destructive (claiming) read (`in`). Every key in `keys_pattern` must be pinned. Returns `{tuple, claim_id}` on a claim, `None` on a probe miss; ack or nack the claim afterward. The tuple carries `sender_session` as `tuple_rd`'s rows do. `timeout_s` follows the same cap as `tuple_rd`: above it the call is refused, not clamped |
| `tuple_ack` | Consume a claimed tuple (`ack`), optionally writing a reply in the same transaction through `reply`, an object with `subspace` and `keys` (required), `dims`, `body` and `ttl_seconds` (RDR-206). Without a reply, unchanged. The reply target must resolve to a `keys+nonce` template (a `keys`-only target is refused); a `nonce` or any unknown key in `reply` is refused, since the engine sets the nonce. A reply to `mailbox/<session id>`, or to `mailbox/<identity id>` for an identity the engine has no record of, is refused before the ack (the call acks nothing; the session id's refusal names the identity it is bound to) |
| `tuple_nack` | Release a claim back to available (`nack`); counts an attempt toward the template's `max_attempts` |
| `tuple_renew` | Extend a live claim's lease before it lapses (`renew`, RDR-206). Returns `{lease_until}`, the engine's own value, never recomputed locally. A `lease_s` above the template cap is refused (`LeaseTooLong`); inside the cap it is clipped to the tuple's expiry. Does not count as an attempt; refused on a lapsed claim rather than resurrecting it |
| `tuple_release` | End a live claim without counting an attempt (`release`, RDR-211) -- a hand-back that is not a failure, unlike `tuple_nack`. Refused on a lapsed claim (`ClaimNotFound`) or a claim held by another claimant (`ClaimOwnership`) |
| `tuple_registry` | The boot-loaded template set: `{digest, sources, templates}`; `doc=true` adds each template's doc block (summary, writers, readers, fields, body, example, see_also) |
| `tuple_list` | Concrete subspaces that exist, optionally filtered by prefix. Pages 100 subspaces by default (bead nexus-xapt8); a truncated page appends `{"_pagination": {"next_cursor": "..."}}`, which you pass back as `after`. `limit=0` or a negative limit clamps to 1 |
| `tuple_stats` | The census for one subspace |
| `tuple_subscribe` | Add a board topic to this session's MCP server subscription list (RDR-211). A queue or a lock is refused naming `in`; a `mailbox/<name>` is refused (RDR-253 Phase 2 retired the name lease: mail goes to the session's identity mailbox, delivered with no subscribe call); at most 32 board topics beyond the identity's mailbox. A board subscription starts 30 seconds before the subscribe call (posts in that margin are pushed, older ones are read with `tuple_rd`) and a wait's posts fold into one notification (nexus-zxthy). |
| `tuple_unsubscribe` | Remove a subspace from the subscription list. The identity's mailbox can never be removed |
| `tuple_subscriptions` | List the DELIVERED subscription set: the identity mailbox (none while the session is unbound), then board topics, each board entry with `since`, the time of the subscribe call; push delivery starts 30 seconds before it (nexus-zxthy). The delivery position itself lives in the engine's per-subscriber stamp. |
| `mailbox_send` | Send to an identity, an agent, or a seat's NAME, resolved at send time (RDR-253 Phase 2). An identity or agent id writes directly; a name resolves through `alias/<name>` to the seat's identity; a session id, a name no seat holds, and an identity id the engine has no record of are refused (writing nothing), the session id's refusal naming the identity it is bound to. Returns `{tuple_id, to, address_kind, from}`. `from` is the sender's claim, not an identity: `from_address` must be an agent id or this server's own session id, and any other session id is refused with nothing written (a server that can resolve no session id of its own, such as the Claude Desktop and Cowork account-plugin server, accepts one). Separately the engine stamps the row's `sender_session` from the writer's minted session token (null when the write carried none), and a recipient's drain hook and channel mark a message whose `from` that stamp does not back: `unverified` (the stamp names a different session), `unattested` (no stamp), or `agent mail, sent under session <S>` (an agent id, sent under S). No mark is not proof of the sender; the tenant is the security boundary ([JDR-002](rdr/joint/JDR-002-tuple-sender-claims.md)) |
| `mailbox_peek` | The prompt-time look at this session's pending mail: message references with a sender label, never a body, in one bounded text (the `UserPromptSubmit` hook response). Takes no arguments. Reads the bound identity's mailbox only, through the engine's owner-only route; a thread reads and moves its own cursor, and a restart shows pending mail again once. Without a usable identity token, on a read failure or past its 1.5 s deadline, or while its breaker is open, it returns one fixed "mail could not be checked" line and makes no change. Needs engine-service v0.1.213 or later. Read and acknowledge a message with `tuple_in` and `tuple_ack`. See [Codex hooks contract](mcp-hosts.md#mailbox_peek-contract) |

**Routing rule of thumb**: `tuple_rd`/`tuple_in` with `timeout_s=0` (the default) are the probe forms — never block. Pass `timeout_s>0` only when the caller intends to wait; a wait of minutes is a loop of parked calls (each capped at 25 s by default), never one long park. There are no separate probe-named tools (`tuple_rdp`/`tuple_inp`) — `timeout_s=0` covers that case on the same tool.

**Failure modes**: a failing tool call returns an MCP error result (`isError: true`) whose content is what the tool sent before (nexus-6b6hq): the `Error: ...` text, or the `{"error": ...}` JSON. The `hook_*` tools never fail this way, and `setup`, `setup_status`, `nx_tidy`, `nx_enrich_beads`, `nx_plan_audit` and `daemon_uninstall` raise, so their error text reads `Error executing tool <name>: ...`. An empty list from `tuple_rd` or `tuple_list` means only no results. The engine renders thirteen typed errors as `{"error": "<code>", "detail": "..."}`; the four most likely to surface from a tool call are `ParkCapExceeded` (429 — the per-claimant or global park cap is at capacity; back off and retry), `TimeoutTooLong` (400 — `timeout_s` above the engine's cap), `TooLarge` (413 — a `tuple_out`/`tuple_ack` field, e.g. `body`, over the engine's size limit), and `CensusTimeout` (503 — `tuple_list`'s own census query exceeded its statement_timeout; the engine is reachable, retry narrower or later). A 502/503/504 during an engine deploy is retried by the client transparently (`rd`/`out` freely, `in` with the same claimant); the deploy gap is a retry, not an error surfaced to the caller — a genuine `CensusTimeout` 503 is distinguishable by its `error` code, not conflated with a deploy-gap retry. See [Tuple Space § Errors](tuple-space.md#errors) for the full thirteen.

### Operators (LLM-backed, RDR-079) — not MCP tools

Each operator spawns a `claude -p --output-format json --json-schema …` subprocess with a task-specific system prompt. Structured output is unwrapped from the wrapper.

**The operators are not on the MCP surface** (nexus-ivi4s). They are plain functions in `nexus.mcp.core`, reached only through `nx_answer` / plan execution: a plan step names a bare verb (`summarize`, `rank`, …), and the plan runner resolves it in-process to `operator_<verb>`. A session cannot call them directly, which keeps ten subprocess-spawning tools and about 4k tokens of schema out of every session. Inside `nx_answer` / `plan_run`, consecutive operator steps collapse into a single subprocess via operator bundling (55–72% latency savings). See [Plan-Centric Retrieval § Operator bundling](plan-centric-retrieval.md#operator-bundling-v4100).

The plan verbs and what each does:

| Plan verb | Purpose |
|---|---|
| `extract` | Pull structured fields (`fields="a,b,c"`) from free text |
| `rank` | Order items by a criterion |
| `compare` | Compare items focused on a specific axis |
| `summarize` | Summarize content (citation-aware via `cited=True`) |
| `generate` | Generate text following a template, grounded in `context` |
| `filter` | Narrow items by a natural-language criterion (RDR-088 §D.4). Returns `{items, rationale[{id, reason}]}` |
| `check` | Cross-item consistency probe (RDR-088 §D.2). Returns the versioned witness payload `{schema_version: 1, ok, evidence[{item_id, quote, role, state, span, tumbler, chash, collection}], rejected[], uncovered[], requires_review}`; `state` is `bound`, `unattributed`, `unresolved` or `ambiguous`, and the host (not the model) writes it, `span` and the source fields |
| `verify` | Single-claim verification against one evidence source (RDR-088 §D.2). Returns `{schema_version: 1, verified, reason, evidence[...same items as check], rejected[], requires_review, citations[]}`; `citations` is deprecated (host-derived quotes of bound and unattributed items) and goes at `schema_version: 2` |
| `groupby` | Partition items by a natural-language key into `[{key_value, items}]` (RDR-093 §D.4). SQL fast-path over `document_aspects` when items carry catalog identity, else `claude -p` |
| `aggregate` | Reduce each `groupby` group to a per-group summary (RDR-093 §D.4). Pairs with `groupby` for the `filter → groupby → aggregate` pipeline |

### Orchestration (RDR-080)

| Tool | Purpose |
|---|---|
| `nx_answer` | Retrieval trunk: `plan_match` → `plan_run` → record. Plan-miss falls through to an inline `claude -p` planner. See [Querying Guide § nx_answer](querying-guide.md#nx_answer-mcp-tool-analytical-queries) |
| `nx_answer_report` | Report that an `nx_answer` continuation handoff (RDR-200) was completed by the caller. Appends a marker-paired report row keyed on the envelope's `continuation_id`, never mutating the handoff row, so `nx answer-runs` can report an honest unreported rate |
| `nx_tidy` | Consolidate T3 knowledge entries on a topic |
| `nx_enrich_beads` | Enrich a bead with execution context (file paths, test commands, constraints) |
| `nx_plan_audit` | Audit a plan for correctness and codebase alignment |

The dispatching `nx_*` tools are async; `nx_tidy` and `nx_plan_audit`
default their `timeout` to 600s, `nx_enrich_beads` to 300s (heavy analytical
workloads — see the failure-modes section). `nx_answer` has no `timeout`
parameter; its per-operator steps carry their own.

One further tool rounds out the server (RDR-126): `daemon_uninstall`
(remove the storage-service OS autostart unit — plus any legacy
`com.nexus.t2` unit left behind by a pre-retirement install — and stop the
engine-service + Postgres stack; destructive, `confirm=true` gated).

### Setup (RDR-228)

Two tools, registered in every session whether or not anything is missing. The
plugin's stand-in server (`conexus/launch/nx_standin.py`), which the launcher
serves when the machine has the plugin and no CLI, offers the same two tools
with the same names, arguments and descriptions; a test pins the two copies equal.

| Tool | Purpose |
|---|---|
| `setup` | Install the Nexus CLI and, for `mode` `local`, a service for it (`autostart` true also starts the service at login; false is the default). `mode` is `local`, `cloud`, `cli-only` or `not-now`; `cloud` connects a managed service and opens a page in the user's browser for the service address, token and tenant (the token never passes through the conversation). Returns at once with the current stage; the work continues in a background process. When nothing is missing it starts nothing. The tool description tells the model to ask the user first and act only on the answer |
| `setup_status` | Report the stage, the log path and the next step of the last or current run, how long the stage usually takes and the earliest time to ask again, or that nothing is missing |

Both start `conexus/launch/nx_setup.py`, the file the launcher names in the
`NX_SETUP_SCRIPT` environment variable, with the server's own Python, and read
its one JSON answer; the server never reads the setup directory. A server that
was not started by the launcher has no such variable, starts nothing, and
answers with the terminal commands (`nx init`). The launcher's value is used
only if it is an absolute path to a file named `nx_setup.py`. A service is usable
when the storage clients' own endpoint resolution succeeds (`resolve_service_endpoint`),
so a saved `service_url` with no resolvable token is not usable. A last run that
failed, was interrupted, ended with `nx doctor` problems or could not detach is
reported even when a service answers. When no usable service is found the server's
`instructions` say what is missing and that the tools fix it, and leave the decision
to the user; `not-now` does not silence that note on this server, and a finished
`cli-only` run does. A provisioned local service that is not running is said as
that, and `setup` with mode `local` starts it without a download. Neither tool is
auto-approved (see Permission auto-approval below).

### Session brief

One tool, registered in every session. SessionStart injects only the rules and the state of this session, plus one index line; the
reference context it used to print is loaded on demand, one topic at a time.

| Tool | Purpose |
|---|---|
| `brief` | Reference context SessionStart does not inject. `topic` is `me` (this seat's own startup note, `identity/<id>` titled `startup`, printed as data for the session to read: nothing executes a note). No `topic` returns the index. The same text as the `nx brief` CLI verb ([CLI reference](cli-reference.md#nx-brief)). A topic that fails returns an error line and costs only that context. Read-only |

### Hook-tier tools (internal plumbing, RDR-215)

The remaining 3 of the 53 registered tools are `hook_*` entries
(`src/nexus/mcp/hooks.py`, `nexus.mcp.hooks.HOOK_TOOLS`). Each ports a
conexus plugin `hooks.json` entry to a `hook_*` MCP tool.
`hook_subagent_start` and `hook_subagent_rules` are what `hooks.json` WIRES for `SubagentStart` (each an
`mcp_tool` call). `hook_auto_approve` is not: it moved to the command tier at
bead nexus-17i1n, because an `mcp_tool` hook cannot return a permission
decision and it shipped inert as an `mcp_tool` entry in conexus 7.55.0. It
stays registered here for diagnosis, and `hooks.json` instead runs the
equivalent `nx-hook` verb (through `nx_hook_shim.py`) on the command tier.
The RDR-184 ledger and RDR-205 projector hook tools were deleted at cleanup
step A1, and the bd-close gate, Stop verification, StopFailure, PostCompact
and divergence-language hook tools (`hook_pre_close_verification`,
`hook_stop_verification`, `hook_stop_failure`, `hook_post_compact`,
`hook_divergence_language_guard`) at cleanup steps A2 and A3; the wire
snapshot moved with them. There is no reason to call any remaining tool by
hand, and their own tool descriptions say so ("not meant to be invoked
directly"). Listed here only so the 53-tool count reconciles with the tables
above, which cover the 50 tools an agent calls directly:

| Tool | Fires on |
|---|---|
| `hook_auto_approve` | PreToolUse — auto-approves an allowlisted `mcp__plugin_conexus_*` tool; gives no answer on PermissionRequest |
| `hook_subagent_start` | SubagentStart — assembles a starting subagent's context (RDRs, T2, T1, tool guidance) |
| `hook_subagent_rules` | SubagentStart — gives an agent type a project lists the project's rules file, in a context string of its own (`subagent_rules`, `subagent_rules_agents`) |

## `nexus-catalog` — document catalog (10 tools)

Full tool names follow `mcp__plugin_conexus_nexus-catalog__<tool>`. No redundant `catalog_` prefix on the short names.

| Tool | Purpose |
|---|---|
| `search` | Metadata search across the catalog (title, author, corpus, file path). The free-text `query` matches titles and metadata only, never document content; content search is the `nexus` server's `search` and `query`. A search with no rows returns a `note` entry saying so (at offset 0), or, past the last row, how many matches lie before that offset, instead of an empty list. `limit` below 1 or `offset` below 0 is refused |
| `show` | Full metadata + all inbound/outbound links for a document |
| `list` | Browse catalog entries with filters (`owner`, `content_type`) and `limit`/`offset` |
| `register` | Add a new document to the catalog |
| `update` | Update metadata on an existing catalog entry |
| `link` | Create a typed link between two documents |
| `links` | Return live links for a document (deleted nodes excluded). Optional BFS via `depth` |
| `link_query` | Query the full link table including orphans (admin / audit view) |
| `resolve` | Resolve a file path, title, or tumbler to a catalog entry |
| `stats` | Summary stats — total entries, link counts by type, orphan counts |

## DEVONthink (retired proxy — use DEVONthink's own MCP server)

The `nx-mcp-devonthink` proxy server (RDR-139 Layer A') was removed
(nexus-goypg, 2026-07-07): every tool it exposed was a curated forward to
DEVONthink's built-in MCP server, which clients now connect to directly —
configure DEVONthink's own server in your MCP client for record/AI/bib/capture
tools (every proxied tool has an exact-name official counterpart EXCEPT
`resolve_google_books_metadata`, whose official superset is
`resolve_book_metadata` — Google Books first, Open Library fallback). The one nexus-specific capability the proxy carried, the
`dt_incorporate` composite (DT-derived `relates` edges + nexus identity
stamped back onto the DT record), lives on as the `nx dt incorporate <uuid>`
CLI verb. The `nx dt` CLI (`index`, `capture`, `highlights`, `open`,
`incorporate`, `install-scripts`) is unchanged otherwise, and nexus still
consumes DT's MCP server internally for link generation
(`nexus.mcp_client.devonthink`).

## CLI-only operations

Some operations are intentionally not exposed as MCP tools — they are destructive, expensive, or maintenance tasks where human-in-the-loop confirmation matters. Available via `nx` CLI only.

| CLI command | Why not MCP |
|---|---|
| `nx store delete` | Destructive T3 document deletion |
| `nx collection info` | Expensive engine-side collection introspection, human-debugging shape |
| `nx collection verify` | Full-collection scan; rarely needed by agents |
| `nx catalog unlink` | Destructive edge removal |
| `nx catalog link-audit` | Full-graph scan, operator-oriented |
| `nx catalog link-bulk-delete` | Bulk link deletion by filter; high blast radius |
| `nx taxonomy *` | Topic curation tasks (discover, review, merge, split, rebuild). Agents benefit from taxonomy via the automatic boost in `search`/`query` |

The Python functions still exist in `src/nexus/mcp/core.py` and `src/nexus/mcp/catalog.py`; they just lack the `@mcp.tool()` decorator.

## Choosing a retrieval tool

Nine tools all answer some form of "find me relevant content"; each tool's
own description names its nearest sibling, but this table is the single
place to compare all of them at once.

| You know... | Use |
|---|---|
| The exact id or title | `store_get` / `store_get_many` |
| Metadata that resolves to a tumbler (owner, file path) | `nexus-catalog` `search` / `show` |
| Only a text fragment to match | `search` |
| You need to know WHICH DOCUMENTS match, not which passages | `query` |
| A scope by `content_type`/`author`/`year`/`subtree` | `search_metadata_scoped` |
| A scope by an extracted aspect field (`problem_formulation`, etc.) | `search_aspect_scoped` |
| A scope by a topic label | `search(topic=...)`; only reach for `search_topic_scoped` when you need the structured chunk-hash ids directly |
| Neighbours of known documents, ranked by content relevance | `search_graph_hop`; use `traverse` (or `nexus-catalog` `links`) instead when you only need the unranked reachable id set |
| An answer that must be reduced/synthesized from many documents | `nx_answer` (minutes, not seconds — see its own description) |
| A prior session's notes or working state | `scratch` (T1, this session only) |
| A durable per-project note or decision | `memory_search` / `memory_get` (T2) |
| Permanent cross-project knowledge | `store_get` / `search` against the `knowledge` corpus (T3) |

`corpus="knowledge"` on `search` and `query`, and the `collection="knowledge"`
default of `store_get`, `store_get_many`, `store_list`, and `nx_tidy`, mean the
same scope: every live `knowledge__*` subject collection. A note `search`
finds, `store_get` finds again with the same literal. With the bare name,
`store_list` lists the subjects and their entry counts rather than every
entry. Pass one subject collection's name to narrow any of these tools to it.

## Routing rule of thumb

| Task | Server | Tool |
|---|---|---|
| Find code that handles retries | `nexus` | `search` |
| Search within a topic | `nexus` | `search` with `topic=` |
| Summarize papers by an author | `nexus` | `query` with `author=` |
| What RDRs cite this paper? | `nexus-catalog` | `links` with `link_type="cites"` |
| What collection is this paper in? | `nexus-catalog` | `search` or `resolve` |
| Persist a research finding | `nexus` | `store_put` |
| Remember for next session | `nexus` | `memory_put` |
| Share a hypothesis with a sibling agent | `nexus` | `scratch` |
| Cache a query plan for reuse | `nexus` | `answer_plan_save` |
| Send a mid-turn message to an agent | `nexus` | `tuple_out` to `mailbox/<agent id>` |

Content (chunks, documents, notes) is on `nexus`; metadata and relationships (entries, typed links, tumblers) are on `nexus-catalog`. `query` crosses the boundary — it uses catalog metadata to scope a content search.

## Pagination

Seven tools return paged results and accept `offset`: `search`, `store_list`, `memory_search` and `answer_plan_search` on the nexus server, and `search`, `list` and `link_query` on the nexus-catalog server. The nexus tools end with a footer; the catalog tools add a `_pagination` entry carrying `next_offset` instead. Footer:

```
--- showing 1-20 of 57. next: offset=20
--- showing 41-57 of 57. (end)
```

Pass `offset=N` back to the same tool to fetch the next page. Default page size is 20 for `store_list`, `memory_search` and catalog `search`, 50 for catalog `list` and `link_query`, and 5 for `answer_plan_search`; `search`'s page-size parameter is `limit` (default 10).

## Permission auto-approval

The plugin installs a `PreToolUse` hook that auto-approves tool calls matching `mcp__plugin_conexus_.*` against an explicit per-tool allowlist, not a blanket wildcard pass-through: `mcp__plugin_conexus_nexus__daemon_uninstall` is deliberately excluded, since it can tear down the storage-service autostart unit and, with `remove_data=true`, irreversibly delete the entire nexus config directory; `mcp__plugin_conexus_nexus__setup` and `mcp__plugin_conexus_nexus__setup_status` are excluded too, because `setup` installs software and the application's own prompt before it runs is a second check on the user's consent. `mcp__plugin_conexus_nexus__brief` is auto-approved: it is read-only and returns what the SessionStart hook used to inject without a prompt. `mcp__plugin_conexus_nexus__procedure_run` is auto-approved: it runs reviewed procedures in a sandbox with read-only verbs. This covers both servers plus the bundled `sequential-thinking` server. Dangerous system operations (force-push, `bd delete`, deploys) are not matched and stay behind the normal confirmation flow.

The separate `sn` plugin auto-approves Serena's read and navigation tools and both Context7 tools. Serena's file and memory writers, `jet_brains_debug` (arbitrary Groovy/Java in the IDE's JVM), `query_project`, `onboarding` and `restart_language_server` get no decision and reach Claude Code's own prompt or auto-mode classifier, as Edit and Write do (nexus-2lf1v; before that every Serena tool was auto-approved). To stop being asked for the writers you use, add them by name to `permissions.allow`.

To enforce stricter permission boundaries on a custom agent, narrow the matcher in `conexus/hooks/hooks.json`.

## Failure modes

The `nx_answer` / `nx_tidy` / `nx_plan_audit` / `nx_enrich_beads` tools, and the `operator_*` functions `nx_answer` plans run, all wrap a `claude -p` subprocess (`src/nexus/operators/dispatch.py::claude_dispatch`). Understanding that substrate explains most of their failure surface.

- **Subprocess timeout (`OperatorTimeoutError`)**: every call to `claude_dispatch` runs under `asyncio.wait_for(proc.communicate(...), timeout=timeout)`. Operator steps default to 300s; `nx_plan_audit` / `nx_tidy` default to 600s.
  - **Symptom**: the tool call raises with a message like `claude -p timed out after 300.0s; partial output (N B stdout, N B stderr) logged to <path>`.
  - **Cause**: the underlying analytical workload (extraction, ranking, comparison, plan audit) genuinely didn't finish inside the budget — bead nexus-7sbf raised these defaults after real workloads were false-timing-out at 60–120s, so a timeout at the current defaults usually means the input is unusually large, not that the timeout is miscalibrated.
  - **Check**: the exception message names the log file directly — `~/.config/nexus/logs/operator-timeout-<UTC-timestamp>.log` — which holds whatever partial stdout/stderr the subprocess had produced when it was killed (SIGKILL to the whole process group via `safe_killpg`, so nested `claude -p` children and tool subprocesses are reaped too, not just the leader). Read that file first — it often shows the child was still mid-tool-call, which tells you whether to raise the budget or narrow the input.
  - **Fix**: pass a larger `timeout` argument to the tool call (callers cannot go *below* the 300s floor — `mcp/core.py::_clamp_subagent_timeout` silently clamps a lower request upward and emits a `subagent_timeout_clamped` structlog warning, so lowering it to "fail faster" during debugging won't work; look for that warning in `mcp.log` if a requested timeout appears to have been ignored), or reduce the amount of content passed in (`items`, `context`, `groups`) so the subprocess has less to reason over.
  - **Verify**: re-run with the raised timeout and confirm the call returns a structured result rather than raising again; for `nx_answer` specifically, `plan_run` emits per-step `nx_answer_step_start` / `nx_answer_step_complete` structlog events to `mcp.log`, so tailing that file during a re-run shows which step is actually slow.
- **`nx_answer` plan-step failure is non-fatal by design**: a single step timing out or erroring inside an `nx_answer` multi-step plan does **not** fail the whole call. `plans/runner.py` catches `OperatorError`/`OperatorTimeoutError` per step (or per bundled segment), logs a `operator_step_failed` structlog warning naming the failing tool and step index, substitutes a sentinel value, and continues the plan.
  - **Symptom**: `nx_answer` returns a plausible-looking answer that's actually missing a step's contribution, or a downstream `$stepN.<field>` reference resolves to an empty/sentinel value instead of raising.
  - **Check**: grep `mcp.log` for `operator_step_failed` around the call's timestamp — the log line names the tool and step index that degraded.
  - **Fix**: same as the timeout entry above (raise timeout / shrink input for that step), or re-run with `structured=True` to inspect which step produced the sentinel.
  - **Verify**: `operator_step_failed` no longer appears for that step on re-run, and the field the plan references is populated.
- **`OperatorOutputError` (non-timeout)**: the subprocess exited 0 but stdout was empty or not valid JSON, or exited non-zero.
  - **Symptom**: `claude -p exited N: <stderr snippet>` or `claude -p produced empty stdout` / `claude -p output is not valid JSON`.
  - **Cause**: usually a malformed `--json-schema`, a prompt that induced free-text output despite the schema constraint, or an actual crash in the child (auth failure, missing CLI).
  - **Check**: the exception carries the first 300 chars of stderr, or the raw stdout snippet — enough to distinguish an auth/CLI problem from a schema-adherence problem.
  - **Fix**: if stderr shows an auth or CLI-not-found error, check that `claude` is on `PATH` for the environment the MCP server process itself runs in (not your interactive shell — see the Desktop-install PATH footgun in `docs/desktop-deployment.md` for the analogous class of bug). If it's a JSON-adherence failure, simplify the schema or the prompt.
  - **Verify**: re-run and confirm a `dict` is returned instead of an exception.
- **Timeout clamping surprises**: because `_SUBAGENT_TIMEOUT_FLOOR = 300.0` silently raises any caller-supplied timeout below it, a caller of `nx_enrich_beads` or `nx_plan_audit` that "already passed a timeout" may not be getting the value it thinks it is.
  - **Check**: `subagent_timeout_clamped` in `mcp.log`, with `requested` and `floor` fields.
  - **Note**: this is expected behavior (nexus-7sbf), not a bug — the floor exists specifically to stop agents from re-introducing false-positive timeouts via low overrides.

## See also

- [Querying Guide](querying-guide.md) — when to use which interface, the `nx_answer` trunk, operator bundling, search quality features
- [Document Catalog](catalog.md) — what the catalog is, link types, purposes, topic taxonomy
- [Architecture § Module Map](architecture.md#module-map) — internal module layout
- [CLI Reference — nx catalog](cli-reference.md#nx-catalog) — CLI equivalents for catalog tools
- [Tuple Space](tuple-space.md) — the RDR-205 coordination substrate the `tuple_*` tools front
