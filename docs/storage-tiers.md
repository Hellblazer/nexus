# Storage Tiers

Nexus organizes data across three tiers with increasing durability. Data flows upward (T1 → T2 → T3).

**Two access paths**: Humans use the `nx` CLI. Agents use MCP tools (`mcp__plugin_conexus_nexus__*`) which call the same Python APIs directly. MCP tools that return lists (`search`, `store_list`, `memory_search`) are paged: pass `offset=N` for subsequent pages. See [conexus/README.md](../conexus/README.md#mcp-servers) for MCP tool details.

**One arbitrator per tier**: Since RDR-152, T2 hard-defaults to the **service backend** (the native `nexus-service` over Postgres 17), and since RDR-155, T3 serving routes through that same service (pgvector). Every consumer routes through the same arbitrator: the host CLI, the MCP server, multiple Claude Code sessions, Claude Cowork agents (via SDK transport) and dev containers. Start it via `nx daemon service start`. The SQLite+FTS5 substrate is GONE (RDR-158 P4, nexus-i711w): the stores were deleted and the `NX_STORAGE_BACKEND[_<store>]=sqlite` opt-out that used to select them now hard-errors with a pointer to the pre-Postgres runbook (RDR-158 P3). Pre-migration SQLite files on disk are frozen migration sources only. Migrate via the last migration-capable 6.x release.

| Tier | Storage | Arbitrator | Transport | Durability | Use |
|------|---------|------------|-----------|------------|-----|
| T1 -- scratch | Service-backed (`HttpScratchStore` via `nexus-service`), PG-only — no in-process opt-out | nexus-service (`nx daemon service`) | nexus-service HTTP | Session only | Working notes, hypotheses |
| T2 -- memory | Postgres 17 via `nexus-service` (the only backend since RDR-158; `=sqlite` hard-errors) | nexus-service (`nx daemon service`) | nexus-service HTTP | Survives restarts | Per-project notes, session context |
| T3 -- knowledge | Postgres 17 + pgvector behind the native nexus-service (both modes); embedding server-side (managed-cloud: always Voyage. local: bge-768 by default, or Voyage when `NX_VOYAGE_API_KEY` reaches the service — nexus-umm29; an engine at or above v0.1.161 with a key and the bge files serves both, RDR-210) | storage-service supervisor (`nx daemon service`) | nexus-service HTTP `/v1/vectors` (`NX_SERVICE_URL` + `NX_SERVICE_TOKEN`) | Permanent | Semantic search, indexed code/docs |
| Catalog | Engine-owned Postgres tables (Liquibase-managed schema, RLS), reached via `HttpCatalogClient` through the `nexus-service` — no local JSONL event log, no `.catalog.db` (both deleted at RDR-158 P4, nexus-i711w) | nexus-service (`nx daemon service`) | nexus-service HTTP | Permanent | Document registry, typed link graph, provenance |

The catalog sits alongside T3 as a metadata layer. While T3 stores document *content* as embeddings, the catalog stores document *metadata* and *relationships*. See [Document Catalog](catalog.md).

### Storage / service-stack architecture

How the access paths reach each substrate today (post-RDR-155). T1, T2, and T3 all serve through the one native `nexus-service`; there is no SQLite opt-out anymore (`=sqlite` hard-errors, RDR-158 P3) and ChromaDB is not a live substrate in any mode. Pre-PG Chroma directories left on disk are relics: nothing in the running system reads them, and there is no path back to that era (Sam, 2026-08-29).

```mermaid
flowchart TD
  CLI["nx CLI"]
  MCP["MCP tools<br/>(mcp__plugin_conexus_nexus__*)"]

  CLI --> T1OPS
  MCP --> T1OPS
  CLI --> T3OPS
  MCP --> T3OPS
  CLI --> T2OPS
  MCP --> T2OPS

  T1OPS["T1 scratch ops<br/>(ephemeral · per-session)"]
  T3OPS["T3 vector ops<br/>(search · store · index)"]
  T2OPS["T2 store ops<br/>(memory · plans · taxonomy · …)"]

  T1OPS -->|"always service<br/>PG-only, no in-process opt-out"| REG
  T3OPS -->|"always service"| REG
  T2OPS -->|"service backend<br/>HARD DEFAULT (RDR-152)"| REG

  REG["ServiceRegistry lease<br/>storage_service_addr.&lt;uid&gt;<br/>(host · port · token)"]
  REG --> SVC

  SVC["native nexus-service<br/>(one binary · every tier)"]
  SVC -->|"server-side embed<br/>bge-768 ONNX (local default) or Voyage<br/>(cloud always; local when keyed)<br/>+ ANN search"| PG[("Postgres 17 + pgvector<br/>T3 vectors")]
  SVC --> PGT1[("Postgres<br/>T1 scratch")]
  SVC --> PGT2[("Postgres<br/>T2 domain stores")]

  SVC --> CAT[("Postgres<br/>catalog (documents · links · manifests)")]
  CAT --- COLREG[("collection registry<br/>collection_id = identity · name = label<br/>(RDR-229)")]
  PG -. "chunks reference<br/>the registry row" .-> COLREG
```

(The [reference architecture diagram](architecture-diagram.svg) covers the *retrieval / planning* layer: query decomposition, the operator DAG, taxonomy and the knowledge graph. That layer is substrate-agnostic; the diagram above is its storage-plane complement.)

## Progressive Formalization (RDR-057)

Nexus treats the three tiers as stages in a progression, not independent
silos. An idea enters at T1 as a working hypothesis, is promoted to T2
when it outlives the session, and is promoted to T3 when it becomes
institutional knowledge. Several RDR-057 features work together to make
this progression observable and to reward information that proves useful
over time:

- **Access tracking** on T1 and T2: every successful read bumps
  `access_count` and `last_accessed`, so the system can see which entries
  actually get used. On T2 that means each time a caller received the row:
  by title, by id, or on a returned search page, never a match ranked past
  the page, for `memory_search` from conexus 8.5.0 against engine-service-v0.1.196
  or later (an older client still stamps every match; RDR-209 Phase 0b; see
  [Configuration § Heat-Weighted T2 Expiry](configuration.md#heat-weighted-t2-expiry)).
- **Heat-weighted TTL** on T2: frequently-accessed notes survive longer
  than their nominal TTL. The formula is
  `effective_ttl = base_ttl * (1 + log(access_count + 1))`. See
  [Configuration § Heat-Weighted T2 Expiry](configuration.md#heat-weighted-t2-expiry).
- **`PromotionReport`** on `nx scratch promote` and `T1.promote()`: the
  promotion result reports `action=new` when the T2 destination is clean
  or `action=overlap_detected` when a full-text scan (Postgres, server-side)
  finds a similar entry under a different title. The promoted row is still
  written; the report only signals that a manual merge may be warranted.
- **Contradiction flagging** during T3 search: the MCP `search` tool
  adds `[CONTRADICTS ANOTHER RESULT]` to any pair on the page it renders where two
  high-similarity chunks come from different `source_agent` provenance,
  surfacing inconsistencies for human review. Off by default; enable with
  `search.contradiction_check: true`. See
  [Querying Guide § Contradiction detection](querying-guide.md#contradiction-detection-rdr-057-phase-3a).
- **`formalizes` catalog link type**: when a higher-abstraction
  representation (extracted entities, RDF triples, structured notes) is
  derived from a raw text chunk, link the two with type `formalizes` so
  the multi-representation relationship is explicit in the graph. See
  [Document Catalog § Link Types](catalog.md#link-types).

## T1 -- Session Scratch

Service-backed since RDR-155 P4b: in service mode `get_t1_database` routes
scratch to `HttpScratchStore` over the one `nexus-service`, scoped by the
Claude session-id resolved by `nexus.session.resolve_session_id()`'s
chain: an explicit argument, `NX_SESSION_ID` env, `CLAUDE_CODE_SESSION_ID` env
(inherited by child Agent-tool and Bash-tool processes, so they resolve the
same session-id as their parent and share scratch space), then the session id
in the process's own identity token file (the file of its nearest Claude
ancestor, or the one a delegated child was handed through `NX_IDENTITY_TOKEN`).
RDR-253 Phase 2 retired the machine-wide `~/.config/nexus/current_session`
file the chain used to end with: nothing writes or reads it, so a second
Claude window can no longer hand another window's tools its scratch. An
explicit `NX_SESSION_ID`/`CLAUDE_CODE_SESSION_ID` with no live lease
fails loud with `T1ServerNotFoundError`; a bare invocation (no env var, no
Claude ancestor) resolves nothing, and its T1 metadata says `unknown`.
Concurrent independent Claude Code windows stay isolated because each has
its own session-id.

An MCP server that Claude Code did not start (`nx-mcp` under Cursor, Gemini
CLI, or a Claude Desktop chat) has no session id to take its T1
scope from (nexus-xs7fp): it has neither env variable, and no Claude
ancestor's token file names a session. "Started by Claude Code" means the
process environment carries `CLAUDECODE` or `CLAUDE_CODE_ENTRYPOINT`, which
Claude Code sets on every subprocess, MCP servers included, and which picks
the remedy text of the error below. Such a server's `scratch` tools report
that T1 is unavailable for the process and every other tool is unaffected.
Set `NX_SESSION_ID` in the server's environment to give it a scratch scope.
No host-local id is minted in its place: nexus-4lkmz decision 2 is "never a
shared identity, never a silent private store". Codex is the exception that needs
no setting: `nx-mcp-codex` mints a T1 session per thread tree from the
`_meta.sessionId` each Codex call carries, so a `spawn_agent` child shares its
parent's scratch (JDR-001 amendment 2026-12-15; [MCP hosts](mcp-hosts.md)).

T2 attribution (the `session` label on `memory_put` rows) resolves through
`resolve_session_id` and so inherits the same chain: a server with no session
carries NULL (nexus-d8yul). Operator dispatch resolves its parent session the
same way. One case the chain cannot close: a host launched from inside a Claude
Code shell inherits that shell's `CLAUDE_CODE_SESSION_ID`, which the resolver
answers (tier 2) before the token file is consulted, so that host keeps the
launching session's scope.

The chroma-backed per-session T1 server (and its `t1_addr.<session_id>`
lease discovery) retired with the chroma substrate. The in-process
`NX_T1_ISOLATED=1` opt-out that survived that retirement is itself retired
(nexus-4lkmz, 2026-08: "T1 exists in PG only"). Setting it now hard-fails
with `T1IsolatedLegRetiredError`. A process outside service-mode routing
raises `T1ServerNotFoundError` rather than inventing a private store.

Everything is wiped at session end: the `SessionEnd` hook flushes flagged entries to T2 and the session's scratch rows expire against the service (backstopped by the 24h TTL sweep). Use `nx scratch flag` (or `nx scratch put --persist`, or `scratch` with `persist=true` over MCP) to mark items for auto-promotion to T2. Flagged entries are copied to T2 when the session closes and also when the MCP server moves to a new session id (`/clear`, `/resume` into another id, `/branch`); the old id's rows themselves still strand (JDR-001), so a flagged row is the one thing that crosses.

**Access tracking (RDR-057)**: Every `T1.get()` and `T1.search()` hit increments `access_count` and updates `last_accessed` on the returned entries (stored as row metadata in the service's Postgres backing store, schemaless-shaped, no client migration). The counts feed the progressive formalization tier model and do not drive expiry of a row, but `last_accessed` counts as session activity: the engine's 24h sweep reaps a whole session only once its newest put and newest get/search are both older than the bound (nexus-mtheb.2; `nx scratch list` does not stamp it).

**Use for**: working hypotheses, temporary notes, in-flight analysis shared across spawned agents.

## T2 -- Memory Bank

Every entry has a project, a title, and content, like a flat filesystem where project is the directory and title is the filename. Entries can have tags and an optional TTL. Keyword search is server-side full-text search over the engine's Postgres. Served through `HttpMemoryStore` over the one `nexus-service` (the only backend since RDR-158: the historical direct-`sqlite3` `~/.config/nexus/memory.db` was the migration source, deleted at RDR-158 P4).

T2 is the persistent local layer that bridges sessions. Notes, project state, and agent relay context survive restarts here. Different usage patterns share the same simple model:

- **Developer notes**: hypotheses, findings, decisions-in-progress via `nx memory put`
- **Project memory**: design notes, working state, active decisions. Store with `nx memory put`, retrieve with `nx memory get`. 
- **RDR metadata**: status, type, priority, dates for each RDR document. See [RDR: Nexus Integration](rdr.md#nexus-integration).
- **Plan library**: saved query execution plans with project scoping, full-text search, dimensional identity (`verb`, `scope`, `strategy` + optional axes), and optional TTL. Thirteen builtin templates (`conexus/plans/builtin/*.yml`; five `*-default` plans plus eight scenario-strategy plans) are seeded via `nx answer-plan reseed`, idempotent by default: only previously-missing builtins insert, `--force` reloads all of them. Access via `answer_plan_save` / `answer_plan_search` MCP tools, or indirectly via `nx_answer` (the retrieval trunk; see [Plan-Centric Retrieval](plan-centric-retrieval.md)). **Auto-growth (RDR-084, closed/implemented)**: when `nx_answer` falls through the plan-match gate onto an inline `claude -p` planner and the resulting ad-hoc DAG runs without error, the plan is auto-saved via `answer_plan_save` with `scope="personal"` so the next paraphrase of the same question can match it. Best-effort: a save failure never affects the answer already returned. TTL is config-driven (`.nexus.yml#plans.ad_hoc_ttl`, 30-day fallback), separate from the builtin templates' own permanent TTL.
- **Agent relay**: context passed between agent invocations
- **Promoted scratch**: T1 entries flagged during a session are auto-flushed to T2 at session end

Data is organized by project via the `--project` flag. TTL values: `30d`, `4w`, or permanent. Default is **permanent** for both `nx memory put --ttl` and the `memory_put` MCP tool (reversed 2026-09-12, nexus-473mx: a caller now asks for a clock explicitly rather than getting one by omission). `ttl<=0` is rejected outright by the engine, not coerced to any special meaning.

**Heat-weighted expiry (RDR-057 Phase 2a)**: T2 `access_count` and `last_accessed` columns track usage: one increment each time a caller received the row (RDR-209 Phase 0b; a `memory_search` older than conexus 8.5.0 sends no page limit and still stamps every match, and counts from before the engine-service-v0.1.196 deploy keep that old one-per-search-match meaning). A read with `access="silent"` stamps nothing. Effective TTL becomes `base_ttl * (1 + log(access_count + 1))`. See [Configuration — Heat-Weighted T2 Expiry](configuration.md#heat-weighted-t2-expiry).

**Expiry quarantines, it does not delete (RDR-207)**: an entry past its effective TTL disappears from every read (`get`, `search`, `list`, the MCP memory tools) but stays in the table. `nx memory list --quarantined` shows these entries. `nx memory reap` deletes one only after a rollup summary covers it, `nx memory restore ID` brings one back as permanent, and `nx memory delete --id ID` removes one outright. A `memory_put` with `replaces` (RDR-238) quarantines the entry it names too, in the same write as the new entry, instead of deleting it; that entry is skipped by the rollup and never reaped, so it stays until you restore or delete it by id. See [nx memory](cli-reference.md#nx-memory).

The access-count increment rides the same server-side transaction as the row fetch, arbitrated by Postgres. `search()` exposes an explicit opt-out (`access="silent"`, used by internal consolidation scans) that skips the increment as a deliberate policy choice, not a fallback.

**Consolidation (RDR-061 E6)**: `memory_consolidate` MCP tool provides three hygiene operations to manage T2 growth over time:

```python
# Find overlapping pairs (Jaccard > 0.7)
memory_consolidate(action="find-overlaps", project="myrepo")

# Flag entries not accessed in 30+ days
memory_consolidate(action="flag-stale", project="myrepo", idle_days=30)

# Preview a merge (dry run)
memory_consolidate(action="merge", project="myrepo",
    keep_id=42, delete_ids="43", merged_content="...", dry_run=True)

# Execute single-entry merge (no confirm required)
memory_consolidate(action="merge", project="myrepo",
    keep_id=42, delete_ids="43", merged_content="...")

# Multi-entry merge (confirm required)
memory_consolidate(action="merge", project="myrepo",
    keep_id=42, delete_ids="43,44,45", merged_content="...",
    confirm_destructive=True)
```

Merges run as a single transaction against the engine so UPDATE and DELETE are atomic. If `keep_id` no longer exists, the merge raises `KeyError` and `delete_ids` survive. A merge that names a quarantined entry, as `keep_id` or in `delete_ids`, is refused too (RDR-207), so a consolidation scan that races with TTL expiry never merges into or out of a hidden row; restore the entry first. `nx_tidy` and `nx_answer` both invoke these operations during periodic hygiene.

**Taxonomy cascade on delete**: When a memory entry is deleted, the T2 facade also calls `db.taxonomy.purge_assignments_for_doc(project, title)` (the `HttpTaxonomyStore` instance), removing any topic assignments that reference the deleted entry and dropping any topics left empty by the deletion.

**Relevance log (RDR-061 E2)**: T2 also holds a `relevance_log` table that records `(query, chunk_id, action)` triples when an agent acts on search results (`store_put`, `catalog_link`). This is internal telemetry, not exposed as an MCP tool. Purged by `T2Database.expire(relevance_log_days=90)` alongside memory TTL expiry.

**Domain split (RDR-063, substrate cut over by RDR-158)**: T2 is implemented as **nine** service-backed domain stores under `src/nexus/db/t2/`: `HttpMemoryStore` (memory), `HttpPlanLibrary` (plans), `HttpTaxonomyStore` (topics + topic_assignments + taxonomy_meta + topic_links), `HttpTelemetryStore` (relevance_log + search/hook telemetry), `HttpChashIndex` (RDR-086; **retired by RDR-187**: the PG table is dropped as of engine v0.1.51, the class remains a shim until the final 410 flip), `HttpDocumentAspectsStore` (RDR-089), `HttpAspectQueue`, `HttpDocumentHighlightsStore` (RDR-139 Layer E), and `HttpTupleStore` (RDR-205 cross-agent tuple space; see the Tuple Space section below). The catalog is the engine's (`HttpCatalogClient`); the SQLite store classes and the local `.catalog.db` were deleted in RDR-158 P4 (nexus-i711w), and the `=sqlite` opt-out hard-errors (P3). **Backend routing (RDR-152/158):** every store routes through the `nexus-service` over Postgres. There is no other backend. `T2Database` is a composing facade: existing `db.put(...)`, `db.search(...)`, `db.save_plan(...)` calls work via delegation, and new code reaches the stores directly as `db.memory`, `db.plans`, `db.taxonomy`, `db.telemetry`, `db.chash_index`, `db.document_aspects`, `db.aspect_queue`, `db.document_highlights`, `db.tuples`. See [Architecture — T2 Domain Stores](architecture.md#t2-domain-stores) for the full map.

**Topic taxonomy**: `HttpTaxonomyStore` (`db.taxonomy`; `CatalogTaxonomy` is the retired pre-RDR-158 name still visible in a few historical comments) discovers topics from T3 collection embeddings using HDBSCAN, labels them automatically with Claude Haiku (`nx taxonomy label`), and uses them for search grouping and relevance boosting. Topics are discovered automatically after `nx index repo`. Operator-curated labels are preserved across re-discovery runs. See [CLI Reference — nx taxonomy](cli-reference.md#nx-taxonomy) for the full command set and [Architecture — Taxonomy](architecture.md#taxonomy) for architecture details.

The taxonomy spans two storage tiers:

*T2 schema*: four tables, served through `HttpTaxonomyStore` over the engine's Postgres:

| Table | Purpose |
|-------|---------|
| `topics` | One row per discovered or manually-created topic, including label, parent, collection, curation state, and top keywords |
| `topic_assignments` | Maps documents to topics. Columns: `doc_id`, `topic_id`, `assigned_by` (`hdbscan` / `manual` / `centroid` / `projection` / `auto-matched` / `split`). Projection rows (RDR-077) additionally carry `similarity` (raw cosine — ICF is applied at query time, never stored), `assigned_at` (ISO-8601), and `source_collection` (origin of the projected chunk; required for ICF aggregation). Projection rows use a prefer-higher UPSERT; other provenance keeps insert-if-absent idempotency (`ON CONFLICT DO NOTHING`). See [taxonomy-projection-tuning.md](exploration/taxonomy-projection-tuning.md). |
| `taxonomy_meta` | Per-collection watermark used to decide whether re-discovery is needed |
| `topic_links` | Aggregated link counts between topics, derived from the catalog link graph |

*T3 centroids*: `nexus.taxonomy_centroids` (one unified table with three nullable typed embedding columns under an exactly-one-populated CHECK, since RDR-191 Phase 4; previously three per-dim tables `taxonomy_centroids_{384,768,1024}`) hold one vector per live topic (cosine space), the cluster centroid computed during `discover_topics`. **Served through pgvector via `nexus-service` (`HttpCentroidStore`) since RDR-155 P4a.2.** Both centroid reads (ANN assignment) and writes go through `HttpCentroidStore`. Chroma is not a live substrate in any mode (RDR-155 P4b, shipped 2026-07-25). `discover_topics` populates the centroids, `rebuild_taxonomy` clears and rebuilds wholesale, `split_topic` replaces one with two.

*Tier interaction*: Discovery reads embeddings from T3, clusters in memory, then writes topics to T2 and centroids to T3 (pgvector). Incremental assignment (for new documents) queries centroids via ANN and writes a `topic_assignments` row to T2, without re-running the full clustering algorithm.

## T3 -- Permanent Knowledge

Since RDR-155, T3 serving routes through the **native nexus-service** (Postgres
17 + pgvector) in BOTH modes. The Python client is `HttpVectorClient`
(`make_t3()` in `db/__init__.py` returns it by default); it talks to the
service over HTTP `/v1/vectors`, reading `NX_SERVICE_URL` + `NX_SERVICE_TOKEN`
with supervisor-lease discovery (`~/.config/nexus/storage_service_addr.<uid>`).
Embedding happens **server-side**, so the choice of model is a property of the
service, not of the client. Managed-cloud mode always runs Voyage. Local mode
runs bge-768 by default, or Voyage when `NX_VOYAGE_API_KEY` reaches the
service (nexus-umm29 carve-out). An engine at or above `engine-service-v0.1.161`
that has both the key and the bge model files boots `dual` and serves both from
the same boot (RDR-210); one with only one of them serves that family alone. The
table below gives each single-family posture:

| | Local mode, default | Local mode, keyed (`NX_VOYAGE_API_KEY`) | Managed-cloud mode |
|---|---|---|---|
| Embedder (server-side) | bge-768 (ONNX, RDR-160) | Voyage (`voyage-code-3` / `voyage-context-3`) | Voyage (`voyage-code-3` / `voyage-context-3`) |
| Dimensions | 768 | 1024 | 1024 |
| Credentials | none required | Voyage API key on the service | Voyage API key on the service |
| Reranking | available: server-side `ms-marco-MiniLM` cross-encoder (RDR-188) | available: `rerank-2.5` | available: `rerank-2.5` |

On an engine that serves one family, a collection embedded under the other is refused
with a 422 (RDR-204's "reads never refused" is the design intent, not today's
behavior; see [RDR-204 § Technical Design](rdr/rdr-204-embedding-profile-and-collection-authority.md)'s 2026-09-15 amendment); changing what the engine can serve needs a service restart, and nothing checks what the change strands first. A dual engine ([RDR-210](rdr/rdr-210-dual-mode-local-engine.md)) has an embedder for both families, so it refuses neither family's collections for want of one; its `embedding_profile` (`voyage` or `bge`, from `NX_EMBED_PROFILE`, which the local supervisor sets) decides which family new collections are minted for, and `nx doctor`'s "Embedding family" row warns when the engine serves no model of that family. Re-running `nx init` or the upgrade ladder's provision leg keeps a Voyage opt-in (see [nx init](cli-reference.md#nx-init) "Local mode with Voyage").

Both modes rerank server-side in the Java engine on `rerank=true`; there is no client-side rerank path (the old `nexus.cross_encoder` rerank caller was deleted at RDR-188 P2.6; that module's ONNX cross-encoder has no live production consumer since its salience caller was also retired at nexus-0hqez, 2026-09-23). A missing local cross-encoder model degrades loud (`rerank_degraded=true`) rather than silently skipping the stage; `nx doctor` flags it.

bge-768 is the standard local-mode service embedder (RDR-160
replaced the earlier MiniLM-384), not an opt-in extra; Voyage in local mode IS
an explicit opt-in (`NX_VOYAGE_API_KEY`, nexus-umm29). Run `nx daemon service
start` to bring the stack up and `nx daemon service status` to verify health
(lease, PG cluster, `/version` handshake with `embedding_mode`).

> **The legacy ChromaDB serving path is gone.** Pre-RDR-155, T3 was backed by
> `chromadb.PersistentClient` (local) or `chromadb.CloudClient` + Voyage
> (cloud). RDR-155 P4b (shipped 2026-07-25) deleted that path outright: the
> `chromadb` dependency is dropped (absent from `uv.lock`), and `nx daemon t3`
> no longer exists as a command (`nx daemon --help` lists `service`,
> `aspect-worker` and `restart-stale`). `db/t3.py` survives as `T3Database`, a facade over an
> injected client that only tests use, not a Chroma-backed serving path; the in-process
> `InMemoryVectorClient` test double is in `db/inmemory_vector_store.py`. A pre-PG install upgrading straight
> to a current release is not migrated and is not detected: it reads as empty.
> Migrate it by the two-hop path in "Installs that predate Postgres" — see [Getting Started § Upgrading an existing
> install](getting-started.md#upgrading-an-existing-install-skip-this-if-this-is-your-first-install).
> Frozen Chroma directories on disk are relics, not a live migration source:
> nothing reads them, and there is no path back to that era (Sam, 2026-08-29).

### Collections

A collection is a row in the catalog's registry (`catalog_collections`). The
row holds the collection's `collection_id`, a number the engine assigns and
never reuses, and its attributes: content type (`code`, `docs`, `rdr`,
`knowledge`), owner, embedding model, model version, dimension and
lifecycle state. Chunks, catalog documents and every other per-collection
table reference the `collection_id`. The engine reads which model
embeds a collection, and whether it is live or quarantined, from its row
(RDR-229).

The collection's name is a label, unique among a tenant's collections that are not superseded.
A new knowledge subject gets a minted label, `c` followed by its id (`c4812`).
`nx index repo` does not mint: the `code`, `docs` and `rdr` collections it
creates are labelled in the four-segment shape below. A rename takes
its content type and owner from the new name, with one exception for a
`code`, `docs` or `rdr` collection's tumbler owner, and has its own guards
([Choosing and Naming Collections](collections.md), Rule 3). Existing labels
stay as they are, typically in one of two older shapes (a `quarantine-`
collection and a renamed one carry other labels):

- the four-segment RDR-103 shape, `<content_type>__<owner_id>__<embedding_model>__v<n>`, for example `knowledge__distributed-systems__voyage-context-3__v1`;
- the pre-RDR-103 two-segment shape, `<content_type>__<repo>-<hash>`, for example `code__myrepo-a1b2c3`.

| Content type | Contents | Managed-cloud model | Local model, default | Local model, keyed |
|---------|----------|---------------------|-----------------------|---------------------|
| `code` | Indexed source code | voyage-code-3 | bge-768 | voyage-code-3 |
| `docs` | Indexed prose files | voyage-context-3 (CCE) | bge-768 | voyage-context-3 |
| `rdr` | Indexed RDR documents | voyage-context-3 (CCE) | bge-768 | voyage-context-3 |
| `knowledge` | Stored agent outputs and notes | voyage-context-3 (CCE) | bge-768 | voyage-context-3 |

A collection is found by its attributes: `nx index repo` asks for the
collection with the repo's content type, owner and model, and a `knowledge`
subject is found the same way, with the subject as its owner. Only a tuple
with no collection yet gets a new one: a `knowledge` subject a minted label,
a repo's `code`, `docs` or `rdr` a rendered four-segment name.

A collection is indexed and queried under the same embedding model: mixing models across one vector space produces near-random similarity scores. The same principle is enforced at query time: multi-collection combined queries are dispatched per embedding-model group by the MCP layer (a corpus spanning `voyage-code-3` and `voyage-context-3` collections issues one query per model and merges results, nexus-3l6gz), and the service rejects a mixed-model collection list outright (`requireHomogeneousModel`, engine-service ≥ 0.1.36).

**TTL and expiry**: `nx store expire` removes expired entries from `knowledge` collections only (content type `knowledge` on the row). Code, docs, and RDR collections are never expired: they are refreshed via re-indexing.

**Use for**: semantic search across sessions, institutional knowledge.

**Choosing a collection** (which content type, how to name a `knowledge` subject, when to reuse instead of create, what goes where): [Choosing and Naming Collections](collections.md). The short version: `code`/`docs`/`rdr` come from `nx index repo` only; `knowledge` collections are named after a durable subject area, never a document, session, source app, or placeholder; type the bare subject and let the catalog find or create the collection by its attributes.

## T3 Backup and Migration (Export/Import)

`nx store export` / `import` operate on **live T3**: both read and write
through `make_t3()`, which resolves to `HttpVectorClient` (the pgvector
serving path) in both local and managed-cloud mode. This is a real backup
path for your current knowledge store, not a legacy-ChromaDB-only tool: a
`.nxexp` file exported today round-trips through the current service.

Collections can be exported to portable `.nxexp` files that preserve all documents, metadata, and embeddings. Importing restores the collection without re-embedding, which saves Voyage AI API costs and time.

```bash
# Export a single collection
nx store export code__myrepo -o myrepo-backup.nxexp

# Export with filters
nx store export code__myrepo --include "*.py" --exclude "*/test_*" -o python-only.nxexp

# Export all collections
nx store export --all -o /path/to/backup-dir/

# Import (restores to original collection name)
nx store import myrepo-backup.nxexp

# Import with path remapping (e.g., after moving a repo)
nx store import myrepo-backup.nxexp --remap "/old/path:/new/path"

# Import into a different collection
nx store import myrepo-backup.nxexp --collection code__newname
```

**Format**: `.nxexp` files contain a JSON header line (format version, collection name, embedding model) followed by a gzip-compressed msgpack stream of records. Embeddings are stored as raw float32 bytes. Each record may also carry an `owner` field (source URI, title, content type, manifest position) naming the chunk's live catalog document at export time; import registers that document in the target collection and writes each chunk together with its manifest row, carrying the vector from the file, so an imported chunk gets its own catalog ownership instead of arriving manifest-less (RDR-192, nexus-wbfpw.31; RDR-223, nexus-z0o2p.19). A document that already owns chunks in the target keeps its chunk list; the file's chunks for it are left out and reported. If that document still lives in another collection, import copies rather than moves: the original is left alone and the target gets its own document with source URI `nxexp://<target>/<original source URI>`. A record with no `owner` (an older export, or a chunk that had none) is grouped under one document per import file instead.

**Safety**: Embedding model validation is enforced on import: importing a `code__` export (voyage-code-3) into a `docs__` collection (voyage-context-3) is rejected to prevent vector space corruption.

## Tuple Space (RDR-205)

The tuple space is the ninth T2 store (`db.tuples`, `HttpTupleStore`), for cross-agent and cross-instance coordination metadata (a mailbox, a work queue, a lock), not for notes or search hits. Eight templates ship today:

- **`mailbox/<address>`**: messages to an agent id or an identity id (RDR-253 Phase 2: never a session id), 7-day retention.
- **`board/<topic>`**, **`queue/<name>`** and **`lock/<resource>`** (RDR-211): a broadcast board (7 days), a shared work queue (2 days) and a mutual-exclusion lock (7 days when idle).
- **`board/ci/<topic>`** (RDR-220): CI status posts, 3-day retention; a topic ending `--owner` (owner, clear, ack and disclaim rows, RDR-252) keeps them 35 days.
- **`aspects`** (RDR-235, a one-segment literal name): the one aspect-extraction queue per tenant, the collection in the task body, 90-day retention.
- **`notice/memory/<project>`** (bead nexus-mm7xj): the engine's write notices for the threads and asks memory projects, 10-minute retention; the engine alone writes it, a client write is refused.
- **`session/state`** (RDR-265, bead nexus-9hs8z.1, a two-segment literal name): one row per Claude session, replaced in place as the session's state changes, 2-day retention measured from the last change (bead nexus-9hs8z.2: a replace of a live row restarts `created_at` and `expires_at`). The body is `{session, state, seen, since, seq}` plus `identity` and `generation` when the hook finds them in the posting process's own identity token file (no engine call); they name what that file says, not that the process still holds the identity, so a reader checks the generation against the engine's ([Tuple space](tuple-space.md) has the detail).

See [Tuple space](tuple-space.md) for the full template table.

Every tuple's `expires_at` is `now + ttl_seconds`, defaulting to and capped at the template's `retention_seconds`: a caller cannot ask for a longer-lived row than the template allows. A resend (`out` on an existing key) sets `expires_at` from the resend's own `ttl_seconds`, never past the row's original `created_at + retention_seconds`; a resend with a shorter explicit `ttl_seconds` than the row's remaining lifetime moves `expires_at` backward, not just forward. Expired rows are invisible to reads (`expires_at > now` is part of every read predicate); consumed rows stay in place, visible to audits, until the same expiry passes. The engine's sweep runs every 6 hours, deleting expired tuple rows and, alongside them, claim-log rows older than `NX_TUPLE_CLAIM_LOG_TTL_DAYS` (default 180).

This is coordination metadata, not a payload store. See [Tuple Space](tuple-space.md) for the full template contract, claim/ack/nack semantics, and size limits.

## Data Flow

```
T1 (scratch)
  | scratch promote / flag-flush
  v
T2 (memory)
  | memory promote
  v
T3 (knowledge)
```

### Promotion methods

- **T1 -> T2**: `nx scratch promote ID --project NAME --title NAME`, or auto-flush of flagged items at session end.
- **T2 -> T3**: `nx memory promote ID --collection NAME` (by numeric row ID from `nx memory list`).

### TTL translation on promote

T3 has no separate `expires_at` field: a chunk row's expiry is computed client-side as `indexed_at + ttl_days`, while a note's TTL counts from its own put time in its catalog entry (`put_at`, below). `nx memory promote` translates T2's TTL one-to-one:

| T2 TTL | T3 `ttl_days` |
|--------|---------------|
| NULL (permanent) | `None` |
| N days | The *remaining* window, not a reset N: computed from the entry's original timestamp so a promote does not silently extend its life |

`ttl_days=0` is rejected outright by `T3Database.put` (the test facade) and, until nexus-nt76j retired it, `HttpVectorClient.put`, the live writer (RDR-194 D5, nexus-tk070.p6b); there is no coercion of 0 to "permanent" anywhere in this path.

### A note's own keys in the catalog

Two notes with identical text share one T3 chunk, and that chunk carries the last writer's `tags`, `category`, `ttl_days` and `source_agent`. Each note's catalog entry therefore keeps its own four values (`tags`, `category`, `ttl_days`, `source_agent`) in its `meta`, written on every put (`nx store put`, MCP `store_put`, `nx memory promote`, a recovery import) in the same catalog write that stamps `meta.doc_id` (the `update` of an existing entry, or the `register` that mints one). A key is written only when the put gives it a real value (non-empty `tags`, `category` and `source_agent`; a positive `ttl_days`). A re-put under the same title replaces them: a key the put leaves unset, which the entry already held, is overwritten with a retraction value (`ttl_days` to `0`, the others to the empty string), so a note re-put without a TTL does not keep the old one. The `0` exists only because catalog `update` cannot delete a `meta` key; it is not an accepted input (`put_note` and `write_note` reject `ttl_days=0`, and the chunk row spells permanent as `null` or absent), and a reader must treat a catalog `ttl_days` of `0` and an absent one alike, as permanent. A write that does not land puts the old values back with the old `doc_id` stamp, unless a newer put of the same content has since written different values for the keys this put wrote (the check compares only those keys). The recovery bundle (`nx catalog export`) reads `tags`, `category` and `ttl_days` from each note's catalog entry, so two notes that share a chunk each export their own; `ttl_days` is a positive integer or `null`, and a catalog `0` or an absent value exports as `null`. An entry that holds none of the four keys and no `put_at` is a legacy one (written before the catalog kept them, or stored with every key unset before `put_at` was added). Every put since writes `put_at`, so a note stored now with every key unset holds `put_at` alone: its entry answers for it, and it exports the three empty as its own values, uncounted. A legacy entry's record carries the three empty: the export never reads a note's keys off a chunk row (RDR-236 Phase 4 Step 1, nexus-6pfgb.65), because the row is the last writer's, a departed co-owner's values stay on it, and a current client no longer writes a note's own facts to its rows. `nx catalog backfill-meta` fills the keys of such a note first, where it can attribute a row to it. The export names each legacy note whose row still held a value, by collection and title, and the summary counts it (`note keys not recovered`); to keep its values, re-put it with its tags, category and TTL, taken from your own records since the row may hold another note's, using a current client before the export. `nx catalog import` writes the values its bundle carries through the note writer, which puts them in the catalog entry as above, with `source_agent` `recovery-import`; a recorded `ttl_days` that is not a positive integer imports as permanent and never raises. Import restarts the clock: the note writer writes a new `put_at` at the import, so a restored note expires `ttl_days` after the import, a second import of the same bundle restarts it again, and a note past its expiry but not yet reaped when exported comes back with a full TTL (the bundle does not carry `put_at`). Importing over an existing permanent note of the same title makes it expiring. The record also carries the note's `entity_key` (RDR-147, the key in the catalog entry's `meta`, or empty), which `nx catalog import` hands back to the note writer; without it an import would re-put the note with no key and retract the one it held. An old bundle has none and imports as before.

Every put also writes `put_at`, the time of that put, the clock the note's own `ttl_days` counts from. `nx store expire` reads `ttl_days` and `put_at` from each note's own entry, never from the chunk row (one row per chunk text carries only the last writer's `ttl_days` and `indexed_at`, so two notes with the same text used to be judged by whichever was put last). The clock is `put_at` and not the entry's `indexed_at` because the engine refreshes `indexed_at` on every manifest write, a heal or a backfill included, and a TTL counted from it would slide later with each one. An entry with `ttl_days` but no `put_at` (written between the two changes) counts from `indexed_at`, which is never earlier than the put: such a note expires late, never early. A note whose entry carries neither key was put before the catalog held its TTL. Such a note is still judged by the chunk row's TTL, but only when it is the chunk's sole live owner and the row is its own write: the row's `catalog_doc_id`, which a note put through `store_put` or `nx store put` stamps and the engine returns on read, is that note's tumbler and the row's `title` is that note's (`note_ttl.row_written_by`; the title because an `.nxexp` import keeps the source box's stamp on each row while the destination mints its own tumblers, so a stamp can equal an unrelated note's tumbler). A row is the last writer's and is not rewritten when a co-owner leaves, so a row that names another note, or none, is not read as this note's TTL; it is counted and left alone. A chunk several of them share, or one a note with its own keys holds, is never judged by the row. So a chunk row's TTL is read as a note's only when that note wrote the row. A re-put, with unchanged text too, starts the TTL over (it writes a new `put_at`). Each note that has lapsed is retired through the note delete path (its manifest retracted, then the document tombstoned, all or nothing per note), and its chunks are then sent to the engine, whose delete anti-join keeps any chunk another live note still holds: a lapsed note whose chunk a permanent note shares is tombstoned and the chunk stays served. Each lapsed note is read again just before it is retired, and skipped if a put has since made it permanent or restarted its clock; the catalog has no compare-and-set, so this narrows the window and does not close it. A `ttl_days` too large to count (past about 2.7 million years) or not a number is permanent. A note that cannot be retired stays live and is reported, and `nx store expire` exits non-zero. **The catalog's `ttl_days` and `put_at` are written only by a client that has the per-note keys (nexus-6pfgb.5), so clients on one tenant should move together.** A re-put by an older client, or by a writer that bypasses the put path (the `.nxexp` import writes chunk rows and leaves the catalog entry's note keys alone, so an imported note makes no TTL claim of its own), rewrites the chunk row and leaves the catalog entry stale. Before it retires a lapsed note the sweep reads the chunk rows that name the note (those stamped with the note's tumbler, whatever title they carry, or that carry its title; `note_ttl.row_names_note`, which can only refuse a retirement and so over-matches: an older client's untitled put, or put under another title, of the note's text stamps the row with the note's own tumbler, and an untitled note is covered the same way) and does not retire it when one records a put the catalog does not: the row's `indexed_at` is more than five minutes after the catalog's `put_at`. A current client writes no `indexed_at` or `ttl_days` to a chunk row (RDR-236 Phase 4 Step 1), so a row that carries them was written by an older client or before Step 1, and a row whose `indexed_at` is not later than `put_at` plus five minutes, or that has none, is ignored whatever its TTL and whatever the engine's `last_written_at` says (the engine bumps that on every chunk write, an identical-text re-put included, so it cannot tell a stale row from a fresh one and is not read): a TTL change by a current client, or an import that made the note permanent, does not hold the note. An entry with no `put_at` is never treated as newer than its rows: the row's TTL differing from the entry's counts, as before. `nx catalog backfill-meta` (dry run) counts and lists the notes the older rule held by the row's TTL alone. Such a note stays live with its chunks, `nx store expire` counts it on the stdout summary line and names it on stderr (the cause may be an older client or an import), and either a re-put with a current client or `nx store delete --title` settles it. A held note never expires until it is re-put or deleted, so a scheduled sweep names it on every run. If the rows cannot be read, or a `store-get` reports more matched rows than it returned, the note is not retired and the run exits non-zero. A row another note wrote last carries nothing about this note, so a permanent re-put by an older client that a same-text co-owner then overwrote is not detected. Collection-wide cost: one catalog listing per knowledge collection per sweep, and one chunk-row read per lapsed note. The `expires in Nd` line on a hydrated chunk or a search hit counts from the same `put_at`.

## When to Use Each Tier

| Scenario | Tier | Why |
|----------|------|-----|
| Quick note during debugging | T1 | Ephemeral, no setup |
| Project decisions that survive restarts | T2 | Local, fast, searchable |
| Research findings for future sessions | T3 | Semantic search across time |
| Indexed code/docs | T3 | Vector similarity + reranking |
| Cross-agent/cross-instance coordination (mailbox, work queue, lock) | Tuple space (`db.tuples`, the ninth T2 store) | Atomic claim under a lease, `ack`/`nack`, dead letter — not a fit for a note or a search hit; see [Tuple Space](tuple-space.md) |

See [cli-reference.md](cli-reference.md) for command details.
