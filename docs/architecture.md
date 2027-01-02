# Architecture

> When in doubt, check `src/nexus/` -- the code is the ground truth.

## Reference Architecture

Four layers: queries come in at the top, get decomposed into plans, executed as a DAG of operators, backed by a catalog-aware knowledge graph. Modeled on the AgenticScholar four-layer reference architecture.

![Four-layer Nexus reference architecture: horizontal bands for Application, Planning, Execution, and Knowledge Representation, with labeled data flow from queries through plans to operators over a catalog-backed knowledge graph.](architecture-diagram.svg)

<details>
<summary>Detailed description of the diagram</summary>

The diagram shows four horizontal colored bands stacked vertically, each labeled in its upper-left corner and representing one layer of the Nexus architecture.

The top band (blue, "Application Layer") contains three side-by-side white boxes representing query categories that enter the system: Retrieval Queries (`nx search`, `search` MCP, `nx memory`); Extraction and Synthesis Queries (`query` MCP, and the `extract`, `summarize` and `compare` plan steps inside `nx_answer`); and Knowledge Discovery and Generation (`nx_answer`, its `generate` plan step, `/conexus:analyze`).

The second band (peach, "LLM-Centric Hybrid Planning Layer") is the tallest. On its left edge, a small stack-of-documents icon labeled "Scholarly Queries" feeds horizontally into a Query Decomposer box (`/conexus:plan-first`). A "Task" arrow branches upward and rightward into two parallel dashed-border subgroups: "Predefined Plan Selection" (containing the plan matcher with dimension and semantic match, an LLM-based rerank step, and a small Plans cylinder) and "Dynamic Plan Generator" (three stacked stages: High-level planning, Low-level operator instantiation, and Validation and self-correction). A horizontal dashed "miss" arrow connects Selection to Generator as a fallback.

Three arrows cross downward from the Planning band into the third band: a dashed "Scope" arrow directly below the Query Decomposer, a dashed "matched" arrow below the Predefined Plan Selection, and a solid "Execution Plan" arrow below the Dynamic Plan Generator on the right.

The third band (green, "Unified Execution Layer") contains, left to right: a cluster of four colored hexagons connected by lines representing the Execution Plan DAG; an Execution Engine subgroup containing a `plan_run` panel (with a miniature DAG glyph) and a Result Cache cylinder labeled T1, connected by a bidirectional arrow; and a Defined Operator Set box divided into three labeled columns — RETRIEVAL (Search, Query, Traverse, FindNode, Filter, GroupBy), SYNTHESIS (Extract, Summarize, Compare, Rank, Generate, Aggregate; plan steps the runner calls in process, not MCP tools), and STATE (`memory_*`, `store_*`, `plan_*`, `scratch_*`, `catalog_*`, `tuple_*`: MCP tools).

The fourth band (purple, "Knowledge Representation Layer") flows left to right: a stack-of-documents icon labeled "Source Documents" feeds an Inner-document Content Extractor (classifier, chunker via tree-sitter across 31 languages, `code_indexer`, `prose_indexer`, `pdf_extractor` running MinerU with a per-page ladder that ends at the PyMuPDF text layer, `bib_enricher`). An arrow labeled "Scholarly Document Knowledge" continues into Problem/Method Taxonomy Construction (`HttpTaxonomyStore`, HDBSCAN plus c-TF-IDF). Below Taxonomy, a Progressive Update box (`auto_linker`, `taxonomy_assign_batch_hook`, `link_generator`: citation and RDR file-path links) connects bidirectionally upward and receives a dashed "new documents" arrow from Source Documents. A "construct" arrow leads right from Taxonomy to the Nexus Knowledge Graph — rendered as a node-link cluster of orange and white circles — representing the three-tier store (T1 session scratch, T2 Postgres via the native nexus-service, T3 Postgres 19 + pgvector behind the same nexus-service) with tumbler addresses and typed links (`cites`, `implements`, `supersedes`, `relates`).
</details>

Source: [`architecture-diagram.svg`](architecture-diagram.svg) — edit the SVG directly, then re-render the PNG with `rsvg-convert -z 1.5 docs/architecture-diagram.svg -o docs/architecture-diagram.png`. The diagram is layered at the concept level; the collection registry and its identity rules (below) are not drawn.

## How It Fits Together

Nexus has three layers: a CLI (for humans) and an MCP server (for agents) that
talk to three storage tiers, an indexing pipeline that fills them, and a search
engine that queries across them.

```
Human                   Agent (Claude Code)
  │                         │
  ▼                         ▼
CLI (cli.py)            MCP Server (mcp_server.py)
  │                         │
  └──────────┬──────────────┘
             │
    ├── Index: classify → chunk → embed → store
    │     (`code__<owner>__<model>__v<n>` etc. below are collection LABELS in the four-segment RDR-103 shape that `nx index` renders; a store may still carry the older `code__<repo>-<hash>` shape, and the registry row, not the string, says which collection it is, see storage-tiers.md)
    │     code: classify(SKIP|CODE|PROSE|PDF) → tree-sitter AST → context prefix → voyage-code-3 → code__<owner>__<model>__v<n>
    │           (code spans under 64 chars merge into a neighbour, never dropped: chunk_floor.py, nexus-x50jb; prose is not floored)
    │     prose: SemanticMarkdownChunker (md) or line-split → voyage-context-3 → docs__<owner>__<model>__v<n>
    │     rdr:   SemanticMarkdownChunker → voyage-context-3 → rdr__<owner>__<model>__v<n>
    │     pdf:   MinerU with a per-page fallback ladder (PyMuPDF text layer as the last rung) → table/formula detection → bib enrichment → voyage-context-3 → docs__<owner>__<model>__v<n>
    │     skip:  .xml/.json/.yml/.html/.css/.lock/etc → silently ignored
    │
    │     Model names above (`voyage-code-3`, `voyage-context-3`) label the
    │     target model, not a client-side API call — the embed request is
    │     always issued through the nexus-service (`HttpVectorClient` →
    │     `/v1/vectors`): cloud installs always route to Voyage AI
    │     server-side; local installs use the bundled bge-768 ONNX model by
    │     default, or route to Voyage when `NX_VOYAGE_API_KEY` reaches
    │     the service (nexus-umm29 carve-out); an engine at or above
    │     engine-service-v0.1.161 with a key and the bge files serves both
    │     from one boot (`dual`, RDR-210). Direct
    │     client-side Voyage calls (`_voyage_with_retry`) are retired code
    │     with no live caller.
    │
    ├── Search: query → retrieve → rerank → topic-boost → group → format
    │     semantic, hybrid (+ frecency)
    │     topic boost: same-topic -0.1, linked-topic -0.05 distance adjustment
    │     topic grouping: T2 assignments (>50% coverage) → fallback Ward clustering
    │
    ├── Taxonomy: T3 embeddings → HDBSCAN → T2 topics → centroid ANN → incremental assign
    │     discover: nx index repo (auto) or nx taxonomy discover (manual)
    │     assign: taxonomy_assign_batch_hook fires on every store_put batch
    │     boost+group: search_engine.py reads db.taxonomy per search call
    │
    ├── Catalog: engine Postgres truth (Liquibase schema, RLS) → HttpCatalogClient → typed link graph
    │     documents: tumbler addressing (1.owner.doc)
    │     links: eight typed kinds (see catalog.md#link-types)
    │     auto-generate: citation links (bib metadata) and RDR file-path links; the code-RDR
    │           heuristic pass is OFF since engine v0.1.57 (nexus-ybj1b), nothing writes `implements-heuristic`
    │     surfaces: MCP nexus-catalog server (10 tools) + nx catalog CLI
    │
    ├── Collection registry: nexus.catalog_collections (RDR-229; see § Collection identity)
    │     collection_id (bigint, the identity) + label (the name, a display string) + attributes
    │     (content_type, owner_id, embedding_model, model_version, dimension, lifecycle_state)
    │     every engine route takes either; every collection-scoped table references the id
    │     a write to a collection with no registry row is refused (422 unregistered_collection)
    │

    └── Storage tiers ([RDR-120](rdr/rdr-120-storage-substrate-split.md) substrate split; service-mediated)
          T1: nexus-service HTTP (HttpScratchStore; session scratch, shared across agent processes; PG-only, no in-process opt-out — nexus-4lkmz)
          T2: nexus-service over Postgres (the write arbiter)
                Nine domain stores behind T2Database, all HTTP clients, plus
                the catalog (reached separately via HttpCatalogClient)
                Transport: HTTP to the nexus-service
                (the SQLite + FTS5 `nx daemon t2` daemon is RETIRED — it
                 arbitrated a single SQLite writer; Postgres does that now)
                memory · plans · taxonomy · telemetry · document_aspects ·
                aspect_queue · document_highlights · tuples · chash_index
                (chash_index's PG table RETIRED: dropped by RDR-187, v0.1.51;
                 the class remains a client-side shim)
          T3: Postgres 19 + pgvector behind the native nexus-service ── nx daemon service start
              Same service in BOTH modes; embedding is server-side
              (managed-cloud mode: always Voyage. Local mode: bge-768 by
              default, or Voyage when NX_VOYAGE_API_KEY reaches the
              service — nexus-umm29 carve-out; an engine at or above
              v0.1.161 with a key and the bge files serves both, RDR-210).
              The client is HttpVectorClient over /v1/vectors; the legacy
              ChromaDB serving path is retired ([RDR-155](rdr/rdr-155-pgvector-t3-consolidation.md)).
                (the model of a collection is its registry row's embedding_model; the
                 labels below are the four-segment shapes `nx index` renders for repo and
                 corpus collections, and the model each is created with)
                code__<owner>__<model>__v<n>       voyage-code-3 (managed) / bge-768 or voyage-code-3 (local)
                docs__<owner>__<model>__v<n>       voyage-context-3 CCE (managed) / bge-768 or voyage-context-3 (local)
                rdr__<owner>__<model>__v<n>        voyage-context-3 CCE (managed) / bge-768 or voyage-context-3 (local)
                knowledge__<owner>__<model>__v<n>  voyage-context-3 CCE (managed) / bge-768 or voyage-context-3 (local)
                c<id>         a new knowledge subject: a label the engine mints (RDR-229), no prefix;
                              its content type and model come from the registry row
```

**Service-mediated T3 storage ([RDR-155](rdr/rdr-155-pgvector-t3-consolidation.md)).** T3 serving routes through the
native nexus-service (Postgres 19 + pgvector + server-side embedding) in
BOTH local and managed-cloud modes. `make_t3()` returns an
`HttpVectorClient` by default; the client reads `NX_SERVICE_URL` +
`NX_SERVICE_TOKEN` with supervisor-lease discovery
(`storage_service_addr.<uid>`). Start it via `nx daemon service start`. The
older ChromaDB serving path (`nx daemon t3`) is GONE — deleted at
[RDR-155](rdr/rdr-155-pgvector-t3-consolidation.md) P4b (`nx daemon` has no
t3 subcommand; frozen Chroma directories left on disk are relics — nothing
reads them and there is no path back to that era; delete them when convenient). T2 domain stores serve through the same service
backend ([RDR-152](rdr/rdr-152-postgres-java-storage-service.md)); the SQLite + FTS5 substrate ([RDR-120](rdr/rdr-120-storage-substrate-split.md)) is
deleted (RDR-158 P4) and its `NX_STORAGE_BACKEND=sqlite` opt-out hard-errors (P3).

**One-service convergence.** Both tiers now serve through the native
`nexus-service`: T3 vectors on Postgres + pgvector, and the T2 domain stores
**hard-default to the service backend** as of [RDR-152](rdr/rdr-152-postgres-java-storage-service.md) (`nexus-gmiaf`).
`NX_STORAGE_BACKEND[_<store>]=sqlite` is retired (RDR-158 P3 — a hard error
with a pointer to the pre-Postgres runbook); the SQLite stores and their single-writer
daemon are deleted. One service backs both tiers.

For container deployments (Claude Co-Work and similar): containers reach the
host's nexus-service for BOTH tiers via ``NX_SERVICE_URL`` +
``NX_SERVICE_TOKEN``. The separate T2 transport (``NX_T2_ADDR`` /
``NX_T2_SOCK``, pointed at the T2 daemon's loopback TCP or UDS socket) is gone
with that daemon — one URL now covers what took three variables. Pattern:

```
# macOS Docker Desktop:
docker run --rm \
    -e NX_SERVICE_URL=http://host.docker.internal:<service_port> \
    -e NX_SERVICE_TOKEN=<token> \
    <image-with-conexus>

# Linux (default bridge):
docker run --rm \
    --add-host=host.docker.internal:host-gateway \
    -e NX_SERVICE_URL=http://host.docker.internal:<service_port> \
    -e NX_SERVICE_TOKEN=<token> \
    <image>
```

UDS-mount works on native Linux Docker (validated by nexus-3d1ph
MVV) but NOT through Docker Desktop's macOS/Windows VM file-
sharing layer (returns ``ENOTSUP``); use the TCP path when the
host is macOS or Windows.

For the full container-integration story (operator-facing setup,
Claude Cowork SDK transport, diagnostic recipes, failure-mode
table) see [`docs/container-integration.md`](container-integration.md).

Data flows upward (T1 → T2 → T3).

**Unified daemon-lifecycle substrate ([RDR-149](rdr/rdr-149-unified-service-registry-substrate.md)).** The daemons
that remain share **one** lifecycle substrate: the leased / fenced / atomic service registry in
[`src/nexus/daemon/service_registry.py`](../src/nexus/daemon/service_registry.py)
(`ServiceRegistry` + `ServiceSupervisor`). Owner discovery, single-writer
election, ungraceful-death reap, restart fencing, self-heal re-assert, and
version-skew cycling all live in that one primitive, parameterized by tier
and scope. The surviving users of the primitive are the storage service
(`daemon/storage_service_daemon.py`, which serves T2 and T3 together) and the
aspect-worker (`daemon/aspect_worker_daemon.py`). The per-tier daemons that
used to sit here are gone: `daemon/t3_daemon.py` (ChromaDB, RDR-155 P4b),
`daemon/t2_daemon.py` (SQLite single-writer, nexus-i711w), and
`daemon/t1_lease.py` (the RDR-149 P4 `ServiceRegistry(tier="t1")` MCP-lifespan
publisher, re-keyed transient `server_pid` → session-id, retired
nexus-8zfwv 2026-08-07). T1 does not ride this primitive at all any more:
its live session lease is a standalone flat file
(`nexus.db.t1.publish_t1_session_lease`, `t1_session_lease.<session_id>`),
outside `ServiceRegistry`, with no election flock and no re-key protocol.
Liveness for the daemons that DO ride the primitive is **lease freshness
(TTL), not pid** — a dead owner's lease ages out, giving pid-reuse immunity.
MinerU (`daemon/mineru_lifecycle.py`, nexus-1qdb9) consumes the substrate's
public `election()` spawn guard rather than a full lease: the PDF pipeline's
`ensure_mineru_running()` elects exactly one spawner per config dir across
concurrent indexing runs (policy-gated by `pdf.mineru_autostart` /
`NX_MINERU_AUTOSTART`, remote-URL-safe, shared warm-up budget). The external
mineru-api binary cannot heartbeat its own lease, so full membership
(publish/heartbeat, conformance TIERS) is tracked as nexus-4yohu.

This collapsed a recurring bug class (the same discovery/single-writer/
self-heal/version-skew defect kept reappearing in whichever tier had not yet
received a per-tier fix). **The standing gate:** any future lifecycle fix
lands in the shared primitive plus the cross-tier conformance suite
([`tests/daemon/test_rdr149_lifecycle_conformance.py`](../tests/daemon/test_rdr149_lifecycle_conformance.py)),
never in a single tier's copy. See
[`src/nexus/daemon/AGENTS.md`](../src/nexus/daemon/AGENTS.md) for the full
rule and the lifecycle-change checklist.

## Catalog & Link Graph

The catalog is a document registry that sits alongside T3, and the split is
deliberate: T3 stores document *content* as vector embeddings, addressed by
content hash, while the catalog stores document *metadata* (title, author,
collection, tumbler address) and *relationships* (citations, implementations,
supersedes) as a graph of nodes agents can traverse without touching vectors.
This is the git/IPFS-style blob (T3 chunk) + tree (catalog manifest) split:
T3 chunks are content-addressed blobs with no notion of document structure or
order; the catalog's `document_chunks` manifest is the sole source of truth
for which chashes compose a document and in what order. Anything that is a
fact about a chunk's POSITION in one document rides the manifest row, because a
chunk text two documents share is one T3 row whose metadata is the last
writer's: the spans (`line_*`, `char_*`) and, since `catalog-046`
(nexus-tko2w), the labels `section_title`, `section_type` and `page_number`
(nullable, with a `labels_written` marker that tells a document's own empty label from a row written before the columns existed; a re-index fills them).

Indexing (`nx index repo`, `nx index pdf`, `nx index rdr`) and MCP `store_put`
auto-register entries via catalog hooks (see [Post-Store Hooks](#post-store-hooks)
below for the hook contract that wires catalog registration, chash dual-write,
and taxonomy assignment together on every write). Agents use the catalog to find
which T3 collection a document lives in (`catalog_search` → `physical_collection`, the collection's label; see [Collection Identity](#collection-identity-rdr-229)),
traverse typed links (`catalog_links`, e.g. `link_type="cites"`), and scope
semantic search to relevant collections instead of searching everything.

**See [docs/catalog.md](catalog.md) for the catalog data model** — tumbler
addressing, span formats (`chash:<hex>` content-addressed spans vs.
positional line/char spans), link types, and the admin/maintenance CLI
surface. The `document_chunks` manifest itself — one row per
`(doc_id, position, chash)`, atomic-REPLACE per document — is described
inline below and in [Index-run fence](#index-run-fence-runfence) below; it
is not separately documented in catalog.md.

### Delete anti-join

`PgVectorRepository#delete` (the engine method every T3 chunk delete funnels
through) is anti-join-scoped against the catalog manifest (RDR-191 F10c, bead
nexus-o8dil.5): a chash is deleted only when NO LIVE `catalog_document_chunks`
row in that `(tenant, collection)` still references it (the same anti-join
idiom `nexus.gc_quarantine_orphans` uses). "Live" excludes tombstoned owners
(a manifest row whose owning document is soft-deleted does not count as
still-referenced), mirroring the file's own `liveChunksCondition` idiom.

By RDR-108 design, identical chunk text in a collection collapses to one row
shared by every document that contains it, so an unscoped delete of
document A's chunks could silently destroy a chunk document B's manifest
still referenced, with no error, surfacing later as `fetchDocumentChunks`'s
`IllegalStateException` on B's now-dangling row. The anti-join is what closes
that hole, and it is unconditional, not opt-out.

**The trade this makes: over-retention is unbounded in time, not "until the
next GC pass."** `nx t3 gc` treats ANY manifest reference as "keep," dangling
or not, so a chunk the anti-join retains because of an already-dangling
manifest row stays until the manifest is reconciled (work that does not run
automatically). The retained chunk is not silently lost (the prior bug); it is
visibly, but indefinitely, stuck until `nx catalog reconcile` or a re-index
repairs the manifest.

**Ordering is load-bearing for every caller.** Because the anti-join counts a
document's own not-yet-tombstoned manifest row as "live," a caller that wants
to delete a chunk it owns must retract that manifest row FIRST: see
`reap_catalog_manifest_for_chashes` in the Catalog module-map row above.
Retracting after the chunk delete (the pre-nexus-o8dil.5 order) means the
manifest row is still live at delete time, so the delete is silently refused
and the after-the-fact retraction tombstones a document whose chunk never
actually left T3. `nx store delete` and `nx store expire`'s `--ttl` reap both
follow the corrected reap-then-delete order; see
[cli-reference.md § nx store](cli-reference.md#nx-store) for the resulting
user-facing exit-code and reported-count contract.

**Tumbler grammar (nexus-v3w9n, catalog-034, 2026-08-28; amended twice same
day — segment COUNT not numeric content, then boundary not schema).** An
owner prefix (`catalog_owners.tumbler_prefix`) is exactly 2 dot-separated,
non-empty, non-blank, dot-free segments (e.g. `1.7`, `bt.1`); a document
tumbler (`catalog_documents.tumbler`) is 3 or more. Segment CONTENT need
not be numeric on the ENGINE side — numeric-ness is the Python client's
`Tumbler.parse` concern (int-segmented), enforced there, unchanged, and
narrower: `nx catalog show` / `catalog_show`'s depth-2-is-owner branch
only fires for a numeric tumbler, so a mnemonic owner prefix (`bt.1`) is
invisible to it. This is disclosure, not a live gap: mnemonic owner
prefixes exist only in the engine's own Java test fixtures — the
2026-08-28 production census found 72 owners, every one shaped `1.N`. See
[`src/nexus/catalog/AGENTS.md`](../src/nexus/catalog/AGENTS.md)'s grammar
bullet for the full disclosure. Never widen the engine grammar.

Enforced at the engine's HTTP API boundary (`CatalogHandler`'s
`TumblerGrammar` validator, HTTP 400 `{"rule": "tumbler-grammar", "field",
"value"}`), NOT by a schema `CHECK` — Amendment 2 (owner decision) deferred
the two `CHECK` constraints (`catalog_owners_prefix_grammar_ck` /
`catalog_documents_tumbler_grammar_ck`) to **nexus-ia69x** after the full
engine-suite measurement showed the test corpus itself is shaped
1-segment-owner / 2-segment-document throughout — raw-SQL fixtures and
shared scaffolding included, well beyond what a syntactic census could
find (1959 tests, 331 broken across 46+ classes). Every external producer
enters through `CatalogHandler`'s HTTP routes (legacy `/register`,
`/owners/upsert`, `/import/owner`, `/import/document`, `/doc/register`,
`/doc/register_many` — see `TumblerGrammar`'s own javadoc for the full
route-by-route VALIDATED/LOOKUP-ONLY table; `/import/document` was a
ship-blocker gap closed in fix round 1); internal minting (`ownerPrefix +
"." + seq`) already conforms by construction, so the boundary is where an
illegal shape can actually be introduced today. The two batch routes
(`/import/owner`, `/import/document`, `/doc/register_many`) validate every
row before the single repository call — one bad row anywhere refuses the
whole batch with zero partial writes. Fix round 1 also closed a
whitespace-only-segment gap (`"1. "` validated as conforming under a bare
`isEmpty()` check) — `TumblerGrammar` now rejects blank segments too, and
the deferred `CHECK` predicates named in catalog-034's header carry the
same `\s`-excluding fix so nexus-ia69x inherits the closed gap.
`catalog-034-tumbler-grammar.xml` still carries the data changeset that
tombstones the two live 2026-05-22 phantom registrations (`1.1`/`1.2`,
registered under a nonexistent 1-segment owner) — that step is
independent of the deferred `CHECK`s and ships regardless. `nx catalog
show` / `catalog_show` resolve a depth-2 tumbler as an owner card rather
than a document lookup (see [cli-reference.md § nx catalog show](cli-reference.md#nx-catalog-show));
the JSON form carries an explicit `"kind": "owner"` discriminator (fix
round 1) so a consumer never has to infer owner-vs-document from key
shape.

**Tumbler allocation and next_seq.** A tumbler's trailing segment is a
sequential number allocated per owner via `SELECT ... FOR UPDATE` on
`catalog_owners.next_seq` (`CatalogHandler.java`); the column tracks the
*last-claimed* value, not the *next* one. WAN round-trip cost on
high-volume single-doc allocation motivated the `register_many` batch path
(`http_catalog_client.py`). `nx doctor` runs a drift check
(read from the engine's `GET /v1/catalog/owners/next_seq_drift`, F30; `health.py` `_drifted_owners` is the Python
oracle of the rule) that compares each owner's stored `next_seq` against the highest child tumbler actually observed; the
converge route `POST /v1/catalog/owners/sweep_next_seq_drift`
(`CatalogHandler.java`) floors every drifted owner's `next_seq` back to a
safe value across all owners in one call.

### Dangling manifest row: the definition of record

**RDR-191 Phase 6 update (bead nexus-o8dil.33), 2026-08-15.** The
manifest-chunk FK this section originally described as "planned" is
SHIPPED and VALIDATEd (`catalog-029-manifest-chunk-fk.xml`, deployed
engine-service-v0.1.76) — shape **(a)** below (the real defect class) is
now REJECTED by the database at write time, not merely detected. The
detection apparatus this section names —
`nexus.manifest_verify(doc_id)`/`manifest_verify_all()`,
`nexus.manifest_orphans(dim)`, and `health._check_dangling_manifests()` —
is RETIRED as a consequence (`catalog-030-retire-manifest-verify.xml`
drops `manifest_verify_all()`/`manifest_orphans(dim)`/`manifest_backfill()`
outright). `nexus.manifest_verify(text)` itself is the ONE exception: it
stays, because `CatalogRepository.completeIndexRun` depends on it
internally for a *different* completeness question (referenced == the
caller's claimed chunk_count) the FK does not answer. The three-shape
taxonomy below remains the correct conceptual model of the row — it is
retained for that reason — but the specific instruments named throughout
this section are historical except where noted.

"Dangling manifest row" has three distinct shapes, only one of which is a
defect. A `catalog_document_chunks` row `c` is examined against its owning
document `d` (`d.tenant_id = c.tenant_id AND d.tumbler = c.doc_id`) and
against whether `(c.tenant_id, c.collection, c.chash)` resolves in
`nexus.chunks`, filtered to the `embedding_<dim>` column its collection
routes to (RDR-191 Phase 4: the three per-dim `chunks_384/768/1024` tables
were unified into one `nexus.chunks` table with three nullable typed
`embedding_384`/`embedding_768`/`embedding_1024` columns under an
exactly-one-populated CHECK, plus three unconditional full HNSW indexes,
one per column). Since RDR-225 (7.73.0) the table is LIST-partitioned by embedding model and then by tenant, the primary key is `(tenant_id, collection, chash, embedding_model)`, every referencing table carries `embedding_model` in its four-column FK, and each tenant leaf has its own HNSW indexes, so the two 1024-dimensional Voyage models no longer share one; the manifest-to-chunk join below is unchanged, because a collection has exactly one registered model:

- **(a) Owner LIVE, no matching chunk row.** REAL dangling — the class every
  producer fix and every gate targets. This is the definition
  `nexus.manifest_verify(doc_id)` / `manifest_verify_all()`
  (`catalog-020-index-run-fence.xml:167-176` / `:240-248`, both join
  `d.deleted_at IS NULL`) and `nexus.manifest_orphans(dim)`
  (`catalog-004-manifest-functions.xml:100/:116/:132`, same join) already
  use, and the one the since-deleted `health._check_dangling_manifests()`
  inherited by calling `manifest_verify_all()` verbatim.
- **(b) Owner TOMBSTONED.** Not dangling — the soft-tombstone contract
  working as designed (`delete_document` deliberately leaves
  `catalog_document_chunks` in place, `src/nexus/catalog/store_hook.py:738-741`).
  These rows await `nx catalog purge-trash --no-dry-run --confirm`'s CASCADE
  reap and are excluded from (a)'s instruments by construction, not by
  omission.
- **(c) Owner ABSENT.** Impossible: `catalog_document_chunks (tenant_id,
  doc_id) -> catalog_documents (tenant_id, tumbler) ON DELETE CASCADE`
  (`fk-001-catalog-cross-store.xml:69`) is a live Postgres FK already —
  distinct from the manifest-row-to-chunk-row edge (`(tenant_id, collection,
  chash)` against `nexus.chunks`), which is also a VALIDATEd FK now
  (`catalog-029-manifest-chunk-fk.xml`, RDR-191).

A raw anti-join with no `d.deleted_at IS NULL` join (as run ad hoc, or as
`catalog-025-collection-not-null.xml`'s one-time cleanup migration
deliberately does) counts **(a) ∪ (b)** together. That is correct for a
backward-looking sweep — it has no reason to leave tombstone residue sitting
in a table it is already touching — but it is a different, larger population
than (a) alone, and the two must never be compared as if they measured the
same thing. `purge-trash`'s stranded-chunk preview is a different axis
again: direction chunk→parent (existing `nexus.chunks` rows with no LIVE
manifest referrer), disjoint from all three shapes above by construction —
a clean reading on one instrument says nothing about any other
(`health.py:3880-3890`). Full reconciliation of specific measured
discrepancies (e.g. 37 vs. 2,951 vs. 6,501 across different RDR-191 GATE-2
census runs) plus the per-instrument definition table: T2
`nexus/rdr-191-dangling-definition-of-record`.

### Chunk identity: the canonical chash ([RDR-180](rdr/rdr-180-content-address-chash-binary-32byte.md))

A **chash IS the 32-byte SHA-256 digest of the chunk text** — the full digest,
never truncated. It has exactly two representations, with a hard rule about
which appears where:

- **Storage form: 32 raw bytes.** Postgres `BYTEA` with
  `CHECK (octet_length(chash) = 32)`. Content-addressable storage keys on the
  *value*, not its rendering; binary makes the width unambiguous (bytes are not
  characters) and halves the key width vs hex text.
- **Interchange form: 64 lowercase hex chars.** JSON wire values, the
  `chash:[0-9a-f]{64}` citation grammar, CLI display, log lines. Hex belongs on
  the wire, never in the key column.

**One encode/decode seam, everywhere.** All conversions between the two forms
go through a single boundary pair per side — nothing else encodes or decodes:

| Side | Storage → interchange | Interchange → storage |
|---|---|---|
| Python client (`chunk_identity.py`) | `to_citation_hex()` | `to_storage_bytes()` |
| Java engine (`db/Chash.java`) | `Chash.toHex()` | `Chash.fromHex()` / `Chash.fromSha256Bytes()` |

Width validation lives inside that seam (the type constructor / the helper),
so a wrong-width value fails loudly at the boundary with the offending length —
never deep inside a transaction.

**Why this is written down** (the bug class this eliminates): historically the
stored chunk id was `sha256(chunk_text).hexdigest()[:32]` — 32 *hex chars* =
128 bits = **half** the digest — while the citation grammar advertised the full
64-hex digest, bridged by silent truncation. "32" meant hex-chars in one place
and bytes in another. The canonical definition above makes the two subsystems
agree at the full 256 bits, by construction.

**Migration status:** the flip SHIPPED (RDR-180 closed 2026-07-20; epic
`nexus-jxizy`): the producer emits the full digest, the engine stores bytea,
and the `chash-rekey` ladder rung rekeyed existing stores (254,846
production rows, zero loss). For every rehashable row the legacy 32-hex was
the strict prefix of the new 64-hex (same text, same digest); the
`chash_alias` table was the collision-free resolver for legacy references in
that window. **Retired (nexus-lgdel.l1, 2026-08-16):** the beneficiary
population reached zero, so `chash_alias` and the whole legacy-reference
resolution route are DROPPED — a legacy 32-hex reference is no longer
resolvable at all; re-index the source to mint a canonical 64-hex chash.

### Combined-query shapes ([RDR-156](rdr/rdr-156-vector-store-capability-leverage.md) Decision 5)

Four MCP tools unify an app-side stitch (vector search, then a second round trip against the catalog or aspects store) into ONE planner-optimizable SQL statement, each backed by a per-embedding-dim `LANGUAGE sql STABLE SECURITY INVOKER` Postgres function (`nexus.search_<shape>_384/768/1024`) that takes the query vector as a plan-time argument so the HNSW index survives the join:

| Tool | Function | Joins in | Retires |
|---|---|---|---|
| `search_metadata_scoped` | `search_metadata_scoped_<dim>` | `catalog_document_chunks` + `catalog_documents` | `query`'s catalog-routing dance (`content_type`/`author`/`year`/`corpus`/`subtree`/`where`) |
| `search_topic_scoped` | `search_topic_scoped_<dim>` | `topic_assignments` + `topics` | app-side topic-label filter-then-rank |
| `search_graph_hop` | `search_graph_hop_<dim>` | a `WITH RECURSIVE` BFS over `catalog_links`, then the two tables above | `query`'s `follow_links` app-side graph BFS + per-collection search + re-join |
| `search_aspect_scoped` | `search_aspect_scoped_<dim>` | the two tables above + `document_aspects` (on `doc_id = tumbler`) | `search` + `operator_filter(source="aspects")`, for the case where the aspect predicate is selective — that two-step path filters AFTER the vector top-N truncation and can silently miss a distant match the predicate would otherwise keep |

The three shapes that take a `where` (`search_metadata_scoped`, `search_aspect_scoped`, `search_graph_hop`) split it the way `query` does (nexus-6pfgb.41, `vectors-048`): every key the stage answers, with every operator (nexus-qpt52, `vectors-049`; `ManifestPushdown.ofExact` compiles each predicate to the jsonpath that is true exactly when `ManifestLabelStage.testValue` is, negative operators and ranges included, and `ManifestRouteBDifferentialTest` holds the SQL to the stage over a matrix) leaves the chunk-row containment (`p_where`) and travels as `p_manifest_path`, tested on the joined row's own per-occurrence object, the one `manifest_search_<dim>` builds. The joined row is already one owning-document occurrence, so a chunk shared by two documents comes back for the one that passes. Only a key the stage does not answer (a chunk-row key) stays in `p_where` as a containment on the chunk row. These shapes have no stage after the search, so the object's `content_type` words are the stage's exact rule and not `manifest_search`'s superset; `ManifestObjectParityTest` compares all thirteen copies of the object and allows that one difference. The six keys vectors-049 added (`bib_year`, `bib_authors`, `bib_venue`, `bib_citation_count`, `indexed_at`, `content_type_shown`) are a second object concatenated behind a `CASE` that folds away at plan time when the predicate names none of them, so a search that does not filter on them pays nothing for them.

`search_aspect_scoped`'s join runs on `document_aspects.doc_id`, not `source_uri` — a precondition the other three shapes don't share. A document whose aspects row has no `doc_id` never joins and is silently excluded from this shape — by design, not a bug; those rows remain reachable through the older `operator_filter(source="aspects")` path, which is keyed on `source_uri` and unaffected. Its field allowlist (`problem_formulation`, `proposed_method`, `experimental_datasets`, `experimental_baselines`, `experimental_results`) deliberately excludes `extras` and `salient_sentences`: both were converted `TEXT` -> `jsonb` by `aspects-003-type-hygiene.xml` ([RDR-194](rdr/rdr-194-fk-census-structural-schema-warts.md)), so a five-field allowlist, not the seven `aspects-001-baseline.xml` originally defined as `TEXT`, is correct here — matching the pre-existing `AspectRepository.ALLOWED_ASPECT_COLUMNS` precedent.

**`doc_id` is the identity of an aspect row (nexus-bocft).** `document_aspects.doc_id` is NOT NULL since `hygiene-001` (that changeset deleted the rows that had none) and the engine upsert refuses a blank one with a 400, so every row names a catalog document; `fk-001` binds it to `catalog_documents` with `ON DELETE CASCADE`. The row's upsert key is still `(collection, source_path)`, and the writers chose different `source_path` values for one `knowledge__` document: the aspect extractor's `source_uri` is built from `source_path` (`src/nexus/aspect_readers.py:172`), often a content-hash string, while the catalog registers a note's `source_uri` from its **title** (`src/nexus/catalog/store_hook.py:286`). So the identity that holds is `doc_id`, not `source_path` or `source_uri`. The gap-fill covers a catalog entry when its tumbler has a row under ANY `source_path`. A stored write removes the stray rows of the same document that it can see: the client probe in `complete_aspect` (one direct delete of the stray it probed, then, on an engine whose `get_by_doc_id` has no order, a re-probe of at most 8 more, all before the claim ack) and, in an engine that carries the change, `AspectRepository.writeAspect` itself, in the upsert's transaction. What that does NOT promise: the client cannot see a stray another process writes between its probe and the upsert, nor a second old row of a document whose own path is already the newest, and until the engine release readers through `get_by_doc_id` can see an arbitrary row of a duplicated document. Rows written before the rule stay until `nx enrich aspects-duplicates --apply`. From the engine release that carries `aspects-006` a unique index on `(tenant_id, collection_id, doc_id)` (`idx_doc_aspects_id_doc_id_uq`) backs the rule, and every aspect writer removes the document's other row before it writes (`AspectDocIdReplace`): the live upsert, both import verbs, a document move, a collection re-home. The index is built only on a store with no duplicate and a completed stamp move: `aspects-006-2` is a `CONTINUE` precondition on the data move `rdr229-stamp-document_aspects` having completed (a fresh install or an upgrade from before RDR-229 therefore builds it at its second boot) and on no document holding two rows, so a store that still holds some skips it unrecorded at every boot and deletes nothing. The engine then logs one warning (`document_aspects_doc_id_index_waiting`) that names the first five groups and `nx enrich aspects-duplicates --apply`; the next engine start after the cleanup builds the index. A wait for the stamp move alone is an INFO line (`document_aspects_doc_id_index_absent`), not a warning. Where the writers disagree about which of two rows stays (the import verbs, a document move, a collection re-home or rename, a tenant load) the rule is the one `aspects-duplicates` keeps: the newer `extracted_at`, then the smaller `source_path`; the live upsert replaces what is stored. A path collision is decided before that rule: a rename gives it to the source side (nexus-v7mn), whatever the document. Going back to an older engine and forward again is in `docs/agents/engine-service-release.md`.

A frecency-boosted fifth shape named in the RDR was retired before implementation (2026-08-28 disposition) — frecency boosting is a ranking adjustment, not a combined *query* in this family's sense.

### Metadata field semantics (chunk vs document level)

Two hash fields look similar but mean very different things. Confusing them produces false-positive panic findings (e.g. "94% redundancy across the corpus" turns out to be 94% of chunks sharing one `content_hash`, which is expected: the chunks of one paper were written by the same file). The table below locks the contract; consult before drawing conclusions from a metadata distribution. One caveat applies to every row: a T3 chunk row is one per (collection, chunk text), so a chunk two documents hold is one row, and its metadata is the LAST writer's (`PgVectorRepository.mergeMetadata`). A chunk-row field that names a document (`content_hash`, `title`, `source_author`, `page_number`, the section labels) is therefore that of whichever document wrote the text last, not of every document that holds it. What belongs to a document lives on its catalog row.

| Metadata field | Level | Keyed on | Set by | Used for |
|---|---|---|---|---|
| `content_hash` | the file of the LAST document to write the chunk | `sha256(file_bytes)` | every indexer (the chunk stamp), and at register time for a repo file's catalog `meta.content_hash` (`indexer.py:1198`) | not a staleness input: a document is current when its catalog fence is `complete` at the file's hash (`index_content_hash`, see [Index-run fence (RUNFENCE)](#index-run-fence-runfence) below) and one chunk of its own manifest is present with the target model (nexus-3ajpd). On a chunk row it is a diagnostic and a repair key; the manifest heal (which now never writes into a document that has manifest rows) still selects rows by it, and `orphan-backfill link-existing` takes it as a candidate key only (it links just the chunks no live manifest of the collection names) |
| `chunk_text_hash` | chunk | `sha256(chunk_text)` (full 64 chars) | every indexer per chunk; healed on an upgraded store by the ladder (`nx upgrade`) | content-addressed link spans (`chash:<hex>`); cross-collection chunk dedup |
| `chunk_text_hash` (as chunk id) | chunk | the full SHA (RDR-180) | every indexer via `chunk_identity.chunk_id` | the chunk natural ID and the `document_chunks.chash` join key; the pre-RDR-180 `[:32]` truncation is retired, and so (nexus-lgdel.l1) is the `chash_alias` legacy-reference resolver that used to bridge it — a legacy 32-hex reference is unresolvable now, re-index the source |
| `source_uri` | document | `file://...` or `x-devonthink-item://<uuid>` etc. | indexer / MCP write paths | persistent URI identity; aspect-extraction routing; audit-membership home detection |
| `source_path` | document | absolute or repo-relative file path | indexer | display + grep targets; legacy path predating `source_uri` |
| `chunk_start_char` / `chunk_end_char` | chunk | char offsets in the source file | indexer per chunk | `chunk:char` span resolution; UI highlight |
| `section_title` / `section_type` / `page_number` | chunk position | tree-sitter / Markdown section header / PDF page | code/prose/PDF chunkers | search-time filtering (`section_type!=references`), answered per (document, position) from the catalog manifest columns of the same names (nexus-tko2w, `catalog-046`); the T3 copy is the last writer's and is consulted only for a row whose `labels_written` is false (legacy) |
| `embedding_model` | document | model id string | every write through the T3 client (`HttpVectorClient`; `T3Database`/`db/t3.py` is the retired serving path kept only as a test facade — see Storage row above) | `voyage-code-3` vs `voyage-context-3` routing; embedding-model drift/staleness detection (`nx doctor`, `indexer_utils.py` re-embed check) |
| `extraction_method` | chunk | PDF-extractor identity string | PDF chunks only, via `pipeline_stages._enrich_metadata_from_extraction` post-pass (streaming) / `doc_indexer._pdf_chunks` (legacy batch path) | retroactively scoping extractor regressions — `mineru` \| `pymupdf`, or the honest mixed aggregate `mineru+degraded` when a page settled below the first MinerU attempt (RDR-237). Documents indexed before RDR-237 keep `docling`, `pymupdf_normalized` and `mineru+docling-degraded`, which stay readable and queryable (nexus-1oguj, new-writes-only — see epistemic-hole note below) |

`doc_id`, `chunk_index`, and `chunk_count` were ALSO chunk-level metadata pre-[RDR-108](rdr/rdr-108-graph-identity-normalization.md). [RDR-108](rdr/rdr-108-graph-identity-normalization.md) Phase 3 retired them; the catalog `document_chunks` manifest is the single source of truth for chunk position within a document. Read paths that need chunk order consult `Catalog.get_manifest(doc_id)` (see `_attach_doc_ids_from_catalog` in `search_engine.py` for the standard fallback).

Legacy fields (`corpus`, `store_type`, `expires_at`) were dropped in [RDR-101](rdr/rdr-101-catalog-t3-metadata-design.md) Phase 5c. They are not present in current writes; older collections still carry them as cargo until the chunk is re-written through the canonical-schema funnel (a re-index) and normalizes them away. **`extraction_method` is NOT one of these** — nexus-1oguj (2026-08) promoted it from dropped-cargo to canonical; the field existed at extraction time long before that fix but was discarded before storage, which is exactly the gap nexus-1oguj closed.

**Epistemic hole (nexus-0qc4b): `extraction_method` is new-writes-only, with no backfill.** Chunks indexed before nexus-1oguj carry no `extraction_method` key at all — not an empty string, absent entirely. A query that treats "key absent" as "not mineru" (or as any other negative extractor claim) silently conflates *unknown provenance* with a *known answer*. Re-extraction would be required to recover the value honestly for old chunks, so there is no cheap backfill; scoping "all mineru-extracted documents" is correct only as of the fix's ship date, and only for chunks written after it. Treat absence as unknown, never as evidence.

For operator runbooks built on this vocabulary see [`docs/operations/t3-health.md`](operations/t3-health.md) (when `nx catalog doctor` reports X) and [`docs/operations/audit-membership-interpretation.md`](operations/audit-membership-interpretation.md) (the 3 contamination axes).

### Index-run fence (RUNFENCE)

(nexus-5xn3k). The original chunk-level `content_hash` matching (a T3 row carrying the file's
hash, since replaced by the fence-first decision below) had one
blind spot: a run that dies partway through leaves T3 and the catalog
manifest *consistently* truncated — every artifact the staleness check
could compare agrees with every other, because all of them were written by
the same broken run. No amount of comparing two truncated artifacts to
each other reveals the truncation. The index-run fence adds a
document-level record of *intent* (a run started) and *verified
completion* (a run finished and was checked whole), orthogonal to whether
the content itself changed.

**Fence fields** on `catalog_documents`, all nullable/empty-default —
absent on rows written by a pre-fence engine or before a document's first
fenced index:

| Field | Meaning |
|---|---|
| `index_state` | `NULL` (unknown/legacy) \| `'indexing'` \| `'complete'` \| `'failed'` |
| `index_content_hash` | the `content_hash` the last **completed** run verified |
| `index_run_id` | opaque id for the run that last touched the fence |
| `index_started_at` | timestamp the current `'indexing'` state began |

**Not a lock.** `index_state='indexing'` is advisory only (nexus-lcmbp
non-goal) — it never means "someone else is running, skip." A retry or a
second concurrent run simply re-stamps the same shape. What it guarantees
is the opposite of a lock: a document can never read as done while a run
against it is in flight or has failed. Since nexus-bhlfy (2026-08-17) every
indexing producer — the repo-walk ChunkBatcher path and the three legacy
fallbacks, not just `doc_indexer` — pairs its `_fence_begin` with a
`_fence_fail` arm, and the repo path's staleness check treats
`index_state IN ('indexing','failed')` as stale regardless of content-hash
match (nexus-cp46b), so a stranded fence always drains on the next normal
run.

**Lifecycle**, driven client-side (`src/nexus/doc_indexer.py`:
`_fence_begin` / `_fence_complete` / `_fence_fail`) against three engine
routes (`CatalogHandler.java`):

| Route | Client call | Effect |
|---|---|---|
| `POST /v1/catalog/index-run/begin` | `_fence_begin` | Stamps `index_state='indexing'` BEFORE the first chunk upsert. Idempotent; advisory-only — a 404 (pre-fence engine) is swallowed with a WARNING and indexing proceeds unaffected |
| `POST /v1/catalog/index-run/complete` | `_fence_complete` | **Fail-closed.** The engine re-runs the manifest-verify predicate (`missing == 0 AND referenced == chunk_count`) inside the SAME transaction as the stamp — an advisory lock (`CatalogRepository`) serializes this against concurrent manifest writes for the same doc. Only on success does `index_state` flip to `'complete'` with `index_content_hash` set. On refusal the engine returns HTTP 409 and the client raises `IndexRunVerifyRefused`; `index_state` is left untouched (still whatever it was), never silently marked done |
| `POST /v1/catalog/index-run/fail` | `_fence_fail` | Stamps `index_state='failed'` from the caller's own exception handler; never raises itself, so a fence-write problem can't mask the original indexing error |

All three routes refuse against a tombstoned document.

**The staleness gate** (`doc_indexer._document_is_current`, nexus-3ajpd) decides
from the CATALOG DOCUMENT. It does not start from a T3 row matched on
`content_hash`: that row is shared by every document holding the chunk text
and carries the last writer's file hash, so the old probe judged an
unchanged document stale (all its rows restamped by another document) and a
changed one with no fence current (another document's identical new bytes
had stamped a row). The fence is the per-document record of what a completed run verified
(`doc_indexer._index_run_fresh`):

1. `index_state == 'complete'` AND `index_content_hash == content_hash` →
   current as far as the fence can tell. The gate then reads one chunk of the
   document's OWN manifest (selected by the manifest chash, not by hash) and
   requires it present in T3 with the target embedding model.
2. `index_state in ('indexing', 'failed')` → stale, no probe. A partial or
   errored run must never read as done regardless of what T3 happens to
   hold right now.
3. Anything else (`NULL`: a document indexed before the fence existed, an
   unresolvable `doc_id`, or a fence-read failure) → stale. The fence has
   nothing to say and no other document-level record carries the hash a
   completed run verified, so a file-backed document that yields chunks is
   indexed once on its next index run and its completion stamps a fence (a
   document with no chunks has none to probe and is indexed on every run); the
   engine skips re-embedding chunks it already holds. An
   unreadable fence fails closed (the document re-indexes for that run), not
   open. Both are Sam's ruling of 2026-10-26, which amends the 5xn3k design
   memo §3.1 and §3.4 (T2 `nexus/5xn3k-design-amendment-2026-10-26`). (Before
   nexus-3ajpd a NULL-fence document skipped on any chunk row stamped with the
   file's hash; `indexing` and `failed` were already stale.)

`nx index repo` uses the same record through its staleness cache:
`build_staleness_cache` records only presence and the embedding model, and
`apply_catalog_content_hashes` fills the hash from each `complete` fence, so
a document the overlay does not reach is stale (`check_staleness` with no
cache applies the gate above).
`nx index repo --since-head` does not sweep the collection: it seeds the cache
for the delta's own documents from the catalog
(`seed_staleness_cache_from_catalog`, one batched manifest read and batched chunk
reads), so a delta file already indexed at its current hash is skipped
(nexus-a3rl7).

**Completion riding the manifest write (nexus-5xn3k.4).** The hot indexing
path rarely calls `/index-run/complete` directly — completion instead
rides the existing flush-grain manifest write, at zero extra round trips:

- `hook_registry.HookRegistry.fire_batch` accepts an optional
  `manifest_complete: dict[doc_id, content_hash]` — the producer's
  file-atomic assertion that a document is WHOLLY contained in this batch.
  It is threaded only to hooks that declare a `manifest_complete`
  parameter (a registration-time signature classification, mirroring the
  existing `catalog_doc_id` dispatch — see [Post-Store Hooks](#post-store-hooks)
  below).
- `manifest_write_batch_hook` (the sole declaring consumer) forwards the
  map to `HttpCatalogClient.write_manifest_many(docs, complete=...)`. On an
  engine that supports it (v0.1.62+), each doc's `complete` entry runs the
  identical fail-closed verify inside the per-doc write transaction — no
  second POST. A refusal does not fail the write (the manifest rows are
  correct; the contract is over-work-never-under-work): the refused doc
  lands in the response's `complete_refused` list instead, alongside a
  `complete_refused_count` scalar carried separately so a truncated list
  is detectable — **callers must parse both**, since a refused doc is not
  fully indexed.
- **Production takes the per-doc path, not the batch ride** (nexus-dcv2k):
  the deployed writer, `_ServiceCatalogWriter`, does not expose
  `write_manifest_many` (the op is absent from both its write-op
  allowlists), so `mcp_infra._manifest_write_loop`'s capability check for
  the batched ride is always False in production. The completion stamp
  instead lands via `mcp_infra._stamp_index_run_complete`, which calls
  `complete_index_run` per document with the same fail-closed contract and
  records the same refusal shape — both paths feed one collector,
  `mcp_infra.get_complete_refusals()`, so the summary consumer sees a
  refusal regardless of which branch stamped it.
- A document the producer claims complete that turns out NOT to start at
  chunk position 0 (a continuation slice, not the whole file) is a
  contract violation the client refuses to stamp — logged loudly
  (`manifest_complete_claim_on_continuation_slice`), never silently
  accepted.

**Reads — RETIRED, RDR-191 Phase 6 (nexus-o8dil.33), 2026-08-15.**
`HttpCatalogClient.manifest_verify(doc_id)` (one document — formerly also
`nx catalog manifest-verify`) and `manifest_verify_all()` (every live
document, grouped by collection — the former `nx doctor` sweep primitive)
are both retired: the manifest-chunk FK makes the dangling state they
diagnosed unreachable. `doc_indexer._manifest_is_fully_present` became an
unconditional `return True` (the FK makes its underlying question
provably always-false) and was deleted with nexus-3ajpd, which made the
staleness gate decide from the document's fence. `CatalogRepository.completeIndexRun`'s
still-live write-path use of the SAME underlying `nexus.manifest_verify(text)` SQL
function answers a *different* question the FK does not.

**Doctor axis.** `nx doctor` separately flags documents stranded in
`index_state='indexing'` past a threshold (read from the engine's
`GET /v1/catalog/index-run/census`; `health.py` `_fence_facts_from_documents` is the Python oracle of the rule) — a distinct failure class from a
manifest-verify miss: missing chunks vs. a fence that never cleared (e.g.
a rolling engine deploy that straddles one multi-batch run's begin/complete
pair, stranding the document in `'indexing'` until a future full re-index
happens to route both calls through upgraded pods).

**CLI — RETIRED, RDR-191 Phase 6 (nexus-o8dil.33).** `nx catalog
manifest-verify TUMBLER_OR_TITLE` used to report one document's
`referenced`/`present`/`missing` chunk counts plus its fence state without
a full corpus scan; see
[cli-reference.md § nx catalog manifest-verify — retired](cli-reference.md#nx-catalog-manifest-verify--retired)
for the current remedy (`nx catalog show TUMBLER_OR_TITLE`'s `index_state`).

### Catalog manifest and migration

Tumbler comparison semantics and the two graph-traversal views
(`catalog_links` vs `catalog_link_query`) are documented in
[docs/catalog.md](catalog.md#how-its-stored) and
[docs/catalog.md § Admin and maintenance](catalog.md#admin-and-maintenance).
The `document_chunks` manifest schema is covered above (§ Metadata field
semantics, § Index-run fence), not separately in catalog.md. The
`ChashIndex` routing table is **retired** (RDR-187): the PG table
`nexus.chash_index` was dropped as of engine v0.1.51. `chash_alias`, the
legacy-reference resolver that briefly survived it, is itself **retired**
(nexus-lgdel.l1, 2026-08-16 — see
[Chunk identity](#chunk-identity-the-canonical-chash-rdr-180) above) —
catalog.md's own ChashIndex/migration-runbook material predates both drops.
`nx t3 reidentify`, the RDR-108 verb that re-keyed legacy chunk ids
([RDR-053](rdr/rdr-053-xanadu-fidelity.md)/[RDR-108](rdr/rdr-108-graph-identity-normalization.md)),
was deleted by RDR-223 P3.3 (nexus-z0o2p.25): it re-upserted through `col.upsert`,
which the service collection stub does not have, and a pgvector chunk id is its
`chash` by schema. Post-[RDR-155](rdr/rdr-155-pgvector-t3-consolidation.md),
T3 serves through pgvector + `nexus-service`, and the upgrade path is
`nx upgrade` — the single trigger that walks the
[RDR-185](rdr/rdr-185-single-ladder-convergent-upgrade.md) ladder, which holds
five data rungs today (the RDR-192 manifest backfill, `note-tags-array`,
`manifest-section-labels`, `manifest-span-fill` and `retire-keys-sweep`) after its
preconditions; the
substrate rung that once carried Chroma onto pgvector died with the Chroma read
path at RDR-155 P4b (see [migration-runbook.md](migration-runbook.md) for the
order of operations).

## Taxonomy

Taxonomy ([RDR-070](rdr/rdr-070-incremental-taxonomy-clustered-search.md)) builds a topic hierarchy over T3 collections using existing embeddings, without re-embedding. HDBSCAN clusters the vectors already stored in T3 (pgvector via `nexus-service`), labels them with c-TF-IDF, and persists topic assignments to T2. Every subsequent `store_put` call assigns the new document to the nearest centroid via ANN lookup. Search then uses these assignments to boost same-topic results and group output.

In local mode, collections whose catalog row says `content_type` `code` are excluded by default (`taxonomy.local_exclude_content_types`, RDR-229) because the general-purpose local embedder (bge-768) clusters code poorly. Cloud mode uses `voyage-code-3` and is unaffected. (As of 6.0, discovery/rebuild/assignment run on the nexus-service backend per nexus-7ydks; `nx taxonomy split` and `project` run there too.)

### Data Flow

```
nx index repo / nx taxonomy discover
  │
  ▼
discover_for_collection()          # taxonomy_cmd.py
  │  fetch ids + texts + embeddings from T3 (page_size=250)
  │  fall back to the local ONNX embedder (bge-768) re-embed only when T3 embeddings absent
  ▼
HttpTaxonomyStore.discover_topics()  # db/t2/http_taxonomy_store.py
  │  sklearn HDBSCAN on N×D float32
  │  c-TF-IDF labels (CountVectorizer + TfidfTransformer)
  │  persist: topics, topic_assignments → T2 (engine Postgres via HttpTaxonomyStore)
  │  upsert cluster centroids → pgvector via nexus-service (HttpCentroidStore)
  ▼
taxonomy_assign_batch_hook()       # mcp_infra.py  (fires on every store_put batch)
  │  reads only the batch's chunk chashes; no embedding is fetched
  │  POST /v1/taxonomy/assignments/assign_from_chashes: the engine matches the
  │  chunks it just stored to taxonomy_centroids (ANN) and inserts-if-absent
  │  into topic_assignments (ON CONFLICT DO NOTHING), server-side
  ▼
search_cross_corpus()              # search_engine.py
  │  default (nexus-tu8wp.3): the batched path, below. The per-collection route
  │  is OPT-IN (NX_SEARCH_PER_COLLECTION=1/true/on/yes); it measured about 2x
  │  slower on the MCP no-rerank shape over the cloud's many small collections
  │  with the same page (the CLI rerank shape is unmeasured).
  │  With the opt-in, one POST /v1/vectors/search-per-collection per
  │  embedding-model group
  │  (nexus-tu8wp.2; the group is the collections that share one embedding model, read from each collection's registry row, nexus-d9xt2):
  │  per_collection_k = max(5, n_results*mult) with the group's largest mult,
  │  limit = max(300, 4*n_results) clamped to 1200 (always 1000 with rerank),
  │  finite thresholds only. Each collection's stats and error_kind become that
  │  collection's part, so thresholds, diagnostics and failed_collections run
  │  as below. A route that cannot serve the group (404, 403 or an edge
  │  refusal, 405, 501: remembered 10 minutes; 500: 60 s; per process, one
  │  single-flight probe) sends the group down the batched path instead; the
  │  batched path, the default:
  │  one POST /v1/vectors/search per group, sized max(n_results*mult, group
  │  size * per-collection floor), capped at 300 and split into sub-batches
  │  above it. The floor is max(5, n_results//2) (nexus-abdp2), or max(5,
  │  n_results*mult) when server rerank, the lexical leg or a post-filter
  │  (a PATH argument, --max-file-chunks) reads the pool; the lean floor shrinks the
  │  candidate pool the later stages see. Thresholds and diagnostics are
  │  resolved per collection (from the route's per_collection stats, or on
  │  the batched path from the row's collection tag)
  │  get_assignments_for_docs(result_ids) → topic_assignments dict
  │  apply_topic_boost(): distance -= 0.1 (same topic), -= 0.05 (linked topic)
  │  topic grouping when assignment coverage >50%
  │  otherwise fall back to Ward hierarchical clustering
```

**Per-collection top-K route (engine, nexus-tu8wp.1).** `POST /v1/vectors/search-per-collection` takes one embedding-model group of up to 256 collections in a single request and returns each collection's own top `per_collection_k` (1 to 300), thresholded per collection from a client-sent `thresholds` map, merged by `(distance, id, collection)` and cut to `limit` (up to 1200), with the rerank stage run once over the merged rows. It exists because a flat `plain_search_<dim>(q, [A, B, ...], n)` hands every slot to a dense collection and returns nothing for a small one. The query is embedded once, then each collection runs as its own single-collection `plain_search_<dim>` statement (its own transaction, serving GUCs and exact re-run) on virtual threads. Three bounds keep it from taking the engine with it. Per request, at most `NX_SEARCH_FANOUT_CONCURRENCY` arms run at once (default half the pool). Across requests, every arm takes one permit from a gate shared by all fan-outs on the pool (`NX_SEARCH_FANOUT_ARM_PERMITS`, default 10 held to the pool minus 2, so 10 at the default pool of 12) before it asks for a connection, so a waiting arm holds nothing and the pool keeps at least two connections for plain search, writes and `/health` (fewer while export or import sessions hold connections). In time, the whole fan-out has a wall budget (`NX_SEARCH_FANOUT_BUDGET_MS`, default 25 s, under the edge's 30 s bound), and each statement is bounded by the smallest of the search statement bound, what is left of that budget and what is left of the request's own budget, computed inside the transaction at the moment it is set. Memory is bounded the same way: each arm's rows are thresholded and counted as the arm finishes and offered to a heap of the best `limit` by `(distance, id, collection)`, so the merge holds at most `limit` rows plus the rows of arms still in flight, not every arm's rows; `per_collection[]` raw counts and drop counts still describe each arm's full row set, before the cut. Failures split by who they belong to. Isolated to the collection, with the others served and the reason in `per_collection[].error` beside a stable `per_collection[].error_kind` (`dimension_mismatch`, `unsupported_dimension`, `statement_timeout`, `fanout_budget_exhausted`): a statement timeout at the search bound (a deterministic slow collection must not fail every search of its group), a dimension problem, and the fan-out budget. Whole request, as 503 and never a partial result: pool or admission exhaustion, an expired request budget (including a statement cancelled by the request budget's bound, with the deadline shape), and any other transient database failure (lost connection, shutdown, serialization failure, class 53 resource exhaustion, a lock timeout). With the opt-in `"lexical": true` (nexus-xd2rc) each collection also runs the text-gated statement of `/v1/vectors/hybrid-search` as its own arm, the top `per_collection_k` by vector distance among the rows the text gate admits, drawn from the same task queue, arm gate and three-way statement bound as its vector arm, with the one query embedding. Those rows are unioned in after the merge: a row both arms returned keeps its vector copy, a lexical row is exempt from the collection's threshold and from the `limit` cut (so `results` can exceed `limit`), and a collection whose vector arm failed serves no lexical rows. With rerank, the extra rows are scored in calls of at most 1000 rows each, not capped by `rerank_max_candidates`, and ordered with the vector rows by `rerank_score`. The envelope echoes `"lexical": true` and each `per_collection` entry gains `lexical_count`, `lexical_ids`, `lexical_error` and `lexical_error_kind`; without the field the response is unchanged. `/v1/vectors/hybrid-search` remains the route for hybrid search itself.

**Cardinality router (engine, nexus-tu8wp.6).** Every plain-search statement, the flat `/v1/vectors/search` one and each per-collection arm alike, first counts the physical rows the collections it selects hold in the tenant, bounded at `NX_SEARCH_EXACT_MAX_ROWS + 1` rows and run in the same transaction, so row-level security supplies the tenant predicate and another tenant's rows in a same-named collection do not count. At or below the threshold the statement turns index scans off and runs once, exact: a PK-prefix bitmap scan or a seq scan, then a sort, which is complete, so the empty-result re-run has nothing to repair. Above it, or with the router off (`NX_SEARCH_EXACT_MAX_ROWS=0`), it is the HNSW path with the empty-result exact re-run as before. A batched search sums across its collections; a fan-out arm compares its own collection's count. It exists because a selective filter on the one shared HNSW index is the common case once searches fan out per collection, and a cold arm walks up to `max_scan_tuples` before the re-run (5 to 43 s measured 2026-10-05). The default is 20000 (RDR-227, 2026-10-10), equal to the per-collection index build threshold `NX_SEARCH_PCI_BUILD_MIN_ROWS`; it was 30000 from engine-service-v0.1.156 (nexus-nqsa7). Above it a statement over one collection uses that collection's own partial HNSW index when a valid one exists. Without one, the walk of the shared leaf index under `relaxed_order` stops at the first rows the collection filter admits, so a full page can miss the collection's nearest rows (recall 0.925 at k=40 on a 27,893-row collection), and the empty-result re-run cannot see it; such a statement walks at `hnsw.ef_search` 1000, which narrows the miss and does not close it. It is not higher because exact arms contend: at 60000 the five code arms searched exact ran five at a time at about 2.5x their solo cost, the 45k- and 58k-row ones 1.1-2.0 s, about 1 s on a warm default search. The route is visible in three places: the boot line `event=search_exact_router`; the slow-statement line `event=vector_search_statement_slow` for a statement over 1 s, which carries the route (`exact`, `hnsw@<ef>` with the `hnsw.ef_search` the statement set, or `unrouted` when the probe never produced a count; a statement that walked its first pass only, below, carries `first-pass@<ef>`, or `first-pass-count@<ef>`, `first-pass-exact@<ef>` or `first-pass-rewalk@<ef>` for the stage its repair reached), the probed rows, the elapsed ms and the collections; and, for a fan-out request, the `top_statements` field of `event=search_per_collection_arm_phases`, which names the three longest statements as `collection:route:ef_search:statement_ms` (`exact` or `hnsw`), a statement that ran into its bound and was cancelled carrying a trailing `!`. That line also carries `sum_hnsw_statement_ms` and `max_hnsw_statement_ms` for the arms not routed exact. A fast flat statement leaves no trace of its route. There is no wire or status change.

**First-pass walk under a filter (engine, nexus-qouqu.1.30).** An HNSW walk filters after the index returns a row, so under a rare filter the iterative walk reads most of the index, and under an absent one all of it before the empty page is repaired by a second, exact statement (24,008 tuples and about 94 ms on a 24,000-row partition). A `/search` of one collection above the router threshold, with a metadata filter on the chunk row, therefore walks with `hnsw.iterative_scan` off first: only the `hnsw.ef_search` candidates the walk finds first, which the iterative walk also returns first, so a page they fill is the same page. A short page is counted (up to `NX_SEARCH_FILTERED_EXACT_MAX_ROWS`, default 50,000) and ranked exact with index scans off, or, on a larger collection, walked again iteratively. That second walk runs under the planner's settings, so the planner may rank it exact even though the route says rewalk. A `max_scan_tuples` cap was measured and rejected: past the first pass a capped walk fills a page from candidates it already visited instead of scanning on, and that page can miss nearer rows. Over several collections (2027-01-01; only a search that is not partitioned, and `NX_SEARCH_MULTI_FIRST_PASS=off` turns it off) the planner estimates a few hundred rows where a filter admits thousands and can rank the whole selection exact at several times the walk's cost (63 ms against 10 ms on 4,445 qualifying rows of 44,571). Its estimate is the same for a common filter and a rare one, so the engine reads 500 rows of the leaf in chunk-hash order, a random sample, and counts those in the selection that pass the filter. When the `hnsw.ef_search` candidates of one pass can be expected to hold two pages (at ef 600 and ten results, 3.3% of the leaf), the first pass turns the sequential scan, the bitmap scan and the sort off. A page it fills is served, so such a page is the walk's approximate answer where the planner might have ranked exact. A short page puts those settings back and runs the statement as it ran without a first pass, iterative scan on, which costs that search two statements. A rarer filter is not forced: its first pass runs under the planner's own settings, so a page the planner ranks exact is one statement, and a short page is repaired as for one collection, with one exception (2027-01-02). When four passes of the iterative walk can be expected to fill the page (at ef 600 and ten results, 0.42% of the leaf) and the first page already holds a quarter of `n_results`, the statement walks on at once without a count (`decision=walk_on`; the planner may rank it exact). A walked page that is still short is counted, then ranked exact at or under the bound (`walk_on_exact`) and served above it (`walk_on_short`). Per-collection arms and manifest-label filters walk as before.

**Client side (nexus-tu8wp.2).** `HttpVectorClient.search_per_collection` returns the envelope, or `None` when the route cannot serve the group: a 404, a 403 or an edge-generated refusal, a 405 or a 501 (written off for 600 s, the way `HttpCatalogClient.chash_positions` remembers its miss) or a 500 (60 s), each logged at WARNING with its status. The write-off is per client instance, so per process: the MCP server keeps it, a fresh `nx` process probes once, and the first probe is single-flight so the parallel groups of one search share it. 429, 502, 503 and 504 (the gateway already retried them) and a 400 or 422 propagate and fail the group. It refuses a 200 whose body is not an object, lacks the `per_collection_k` or `limit` echo, does not account for every requested collection, or carries a row without a string `id` and numeric `distance` or a count of the wrong type (`PerCollectionEnvelopeError`; the route is switched off for 60 s and `search_cross_corpus` falls back to the batched path for that group). The route is opt-in since nexus-tu8wp.3: it runs only when `NX_SEARCH_PER_COLLECTION` is `1`, `true`, `on` or `yes` (any case); unset and every other value keep the batched path, because on the MCP no-rerank shape over the cloud's many small collections the route measured about 2x slower than the batched path (warm, 2.77 s against 1.42 s; 105 exact scans against a few combined statements) with the same page; the CLI rerank shape is unmeasured (that leg was voided by Voyage 429s). `X-Nexus-Skipped-Collections` names have no `per_collection` entry and read as collections with no rows. `search_cross_corpus` makes one request per embedding-model group, sending `per_collection_k` equal to what the pre-batching one-call-per-collection fan-out asked each collection for (the group's largest over-fetch multiplier when a group mixes corpora, as local bge-768 does), `limit = max(300, 4n)` clamped to 1200 (with rerank on, always 1000, so the reranked pool is as deep as the route allows; the route thresholds before it reranks and the batched path reranked per batch, so the rerank-on page differs from the old one and is measured at nexus-tu8wp.3), and only finite thresholds (`threshold_override=inf` sends none). `error_kind` maps onto existing handling: `dimension_mismatch` and `unsupported_dimension` join the stale-orphan dimension class (a whole-scope failure raises `SearchEmbeddingProfileMismatchError`); `statement_timeout`, `fanout_budget_exhausted` and any other error report the collection in `failed_collections` and serve the rest. A request the engine fails as a whole marks the group's collections failed with the engine's text; a 400 saying the collections mix models is retried one collection per request through a pool of 8, and the group is remembered for 10 minutes. Under `--lexical` the client sends `"lexical": true` (nexus-bbtc2: by default; `NX_SEARCH_ROUTE_LEXICAL=0`, `false`, `off` or `no` turns it off and the leg runs on `/hybrid-search`), so the leg costs no second round trip: the engine's lexical rows come back unioned in, threshold-exempt and outside its `limit` cut, the vector copy winning a tie. A lexical arm that fails raises `LexicalLegUnavailableError`, except one the statement bound or the fan-out budget stopped (`lexical_error_kind` `statement_timeout` or `fanout_budget_exhausted`; the arm shares both with the vector arms), whose collection runs its lexical leg on `/hybrid-search` instead. Against an engine that does not echo `lexical` (one before the field), every collection of the group runs the leg on `/hybrid-search`, batched as before, and its rows are unioned in threshold-exempt. An optional `content_chars` (integer >= 1) caps each returned row's text at that many code points after the rerank, so the rerank still scores the full text (nexus-tao37); the MCP `search` and `query` tools send 300 because they display 200- to 300-character snippets, and `nx search` sends nothing and keeps the full text. `REQUIRED_ENGINE_VERSION` now pins an engine that carries the route, so the batched path is the default (nexus-tu8wp.3) and also the route's fallback when an opted-in client meets an engine or edge that does not serve it.

**Search statement timeout (search-503).** A search statement that runs past the engine's per-statement bound (`NX_SEARCH_STATEMENT_TIMEOUT_MS`, 30 s by default) is answered HTTP 503 with reason `search_statement_timeout`, carrying `bound_ms`, `collection_count` and `route`. The client raises `SearchStatementTimeout`, a `VectorServiceError` with those three fields. It does not resend it (the same statement runs to the same bound again): neither the gateway retry nor `_vector_with_retry` retries it, and it sets no machine-wide gateway hold. The combined search does not split it into one call per collection: `search_cross_corpus` reports every collection of the timed-out batch as failed, and a call in which every collection timed out raises one `SearchStatementTimeout`. The remedy is a narrower search (fewer collections, a filter, a smaller `n_results`). Engines up to 0.1.211 still send a 500 for a timeout, which takes the older path. A search that runs out of fan-out answers HTTP 503 `search_fanout_exhausted` instead, and the client resends it once after `Retry-After`, then raises `SearchFanoutExhausted`; the remedy there is to try again shortly or narrow the search.

### Storage

**T2 tables** (engine Postgres via `HttpTaxonomyStore`; `CatalogTaxonomy` is the retired pre-RDR-158 name):

| Table | Purpose |
|-------|---------|
| `topics` | One row per discovered topic: label, collection, centroid_hash, doc_count, review_status, terms |
| `topic_assignments` | doc_id → topic_id mapping, `assigned_by` (`hdbscan`, `auto-matched` on a rebuild, `centroid` for an incremental assign, `manual` for `nx taxonomy assign`, `projection` for `nx taxonomy project --persist`) |
| `taxonomy_meta` | Per-collection discover stats (last_discover_at, last_discover_doc_count) |
| `topic_links` | Aggregated inter-topic link counts derived from catalog link graph |

**Autovacuum on `nexus.chunks` (engine, nexus-s9wav).** PostgreSQL 17 accepts storage parameters on a leaf only, and autovacuum visits leaves only, so the settings live on every tenant leaf and not on the parent or the model partitions. Each leaf carries `autovacuum_vacuum_scale_factor = 0.05`, `autovacuum_vacuum_threshold = 1000`, `autovacuum_vacuum_insert_scale_factor = 0.05` and `autovacuum_analyze_scale_factor = 0.02` (Sam's ruling of 2026-10-18; the default scale factor of 0.2 waits for about 50,000 dead rows on a 250,000-row leaf, past the 8% dead fraction that slowed search in conexus-h2ol). The same in local and cloud mode. A new leaf (a new tenant's, or a new model's) is made with them by `partition_ensure_leaf`; the runAlways changeset `vectors-034-2` sets them on every existing leaf at each boot and alters only a leaf that lacks one of the four. Only those four values are set: a different value for one of them is reset at the next boot, and every other reloption is kept (`autovacuum_enabled`, the vacuum cost delay and limit, `fillfactor`), so a leaf with `autovacuum_enabled = false` still defeats the policy. The post-migrate step `ChunksLeafAutovacuumCheck` logs `event=chunks_leaf_autovacuum_checked leaves=N policy_unset=M autovacuum_disabled=K` after every boot, at WARN naming the leaves when M or K is above 0. The policy costs steady-state work: vacuum runs about 4x more often (0.2 to 0.05), insert-driven vacuums fire with no deletes, and each HNSW VACUUM scans every HNSW index on its leaf (conexus-h2ol measured 367.6 s for one). The first boot ALTERs each leaf once (a catalog change per leaf, models x tenants, no rewrite), and every leaf already past 5% dead or 5% inserted becomes eligible for autovacuum at once, a wave right after the deploy. A leaf the self-heal cannot lock within 5 s or does not own is skipped with a server-log WARNING and set at the next boot. `taxonomy_centroids` is not covered. Instance-level autovacuum settings (`autovacuum_max_workers`, the cost limit, `maintenance_work_mem`) stay with the operator, and conexus should review them before the cloud deploy.

**Bloat per leaf (engine, nexus-dxsjc).** `GET /v1/status` carries `chunks_leaf_bloat`, an aggregate view of that policy, counts only because the route is unauthenticated (Sam's ruling, 2026-10-19): `LeafBloatCatalog` reads every ordinary leaf of the `nexus.chunks` tree (the same `pg_inherits` walk as `ChunksLeafAutovacuumCheck`, never the partitioned parent, whose statistics are empty), its `n_live_tup`, `n_dead_tup`, `last_autovacuum` and `vacuum_count + autovacuum_count` from `pg_stat_user_tables`, its `pg_class.reltuples` and its reloptions, through jOOQ's name-based DSL. `LeafBloatSweep` runs that read on a task of its own at `NX_SEARCH_PCI_SWEEP_SECONDS`, apart from the router's `PciIndexSweep` so a failing statistics read cannot make the router's index set look expired, and the route serves its cache (RDR-227 forbids a catalog query on the status route). **"Over" means autovacuum is overdue, not a flat fraction.** Autovacuum starts on a leaf when its dead rows pass 1000 + 0.05 x rows (the s9wav policy); a flat dead fraction ignores the 1000-row base, so a leaf of a few thousand rows sits far above 10% dead while autovacuum correctly leaves it alone. A leaf is therefore overdue only when `dead > 1000 + 0.10 x rows`, the base plus twice the scale, where rows is the larger of `live + dead` and the planner's `pg_class.reltuples` (the figure autovacuum scales by; `n_live_tup` is zeroed by a crash, a restore or a statistics reset and stays 0 until the next vacuum or analyze, which would otherwise make a large leaf with a few deletes read overdue); the per-leaf `dead_fraction` is kept in the engine for the log, not put on the wire. The sweep keeps, per overdue leaf, when it first read overdue and its vacuum count then. On a later read where it is still overdue it is `pinned` if a vacuum has finished since (the estimate is fresh and the dead rows remain: an old xmin from a long transaction, an idle-in-transaction session or a replication slot), `starved` if none has and it has been overdue for 30 minutes (`LeafBloatSweep.OVERDUE_WARN_AFTER`, a clock duration that does not move with the sweep period), and `waiting` otherwise, which covers a vacuum in flight (one HNSW VACUUM scans every index on its leaf and can outlast a period). A read where the leaf is not overdue clears the record, and so does a gap longer than the view survives. The `nx doctor` row "Chunks leaf bloat" warns on `pinned` and `starved`, from the counts, which cover every leaf, and separately on a leaf missing a setting, with `autovacuum_enabled` off, an expired view, or reads that have failed since boot with none ever succeeding. The log carries one WARN per leaf when its problem appears or changes (`event=chunks_leaf_bloat_leaf`, naming the leaf with its dead and live rows) and one INFO when it clears, not one per period; the engine log is where the leaves are named. **The status object carries aggregates only**: `leaves_total`, `policy_unset`, `autovacuum_disabled`, `overdue`, `pinned`, `starved` and `max_overdue_for_seconds`, plus the sweep-health fields and the rule constants. It carries no leaf name, no per-leaf row count and no per-leaf `pci_` index, because the route is unauthenticated and a cloud engine has a leaf per tenant per model (a leaf name carries a hash of the tenant); a test fails if any appears. Leaves are named over HTTP only by `GET /v1/admin/chunks-leaves` (nexus-i827c), behind `AuthFilter` and an operator check in `ChunksLeavesHandler` (the root token; a tenant token is 403, no credential 401), from the same cache; it lists each leaf that is pinned or starved, lacks a policy setting or has autovacuum off, with its rows, last autovacuum, overdue state and `pci_` index bytes, and `nx doctor --verbose` prints it. `/v1/status` carries no `pci_` index size: an index is partial, on one collection, while a leaf's `live_rows` count every collection of a (model, tenant) pair, so index bytes over the leaf's rows is no bytes-per-row figure; the admin listing reports the sum of the leaf's `pci_` index bytes beside its rows as two facts, not a ratio. RDR-230 computes its own per-collection inputs, and its comparison with the size at build time (an anchor written when the index is built) is its own.

**Centroid storage** (`nexus.taxonomy_centroids`, one unified table with three nullable typed `embedding_384`/`embedding_768`/`embedding_1024` columns under an exactly-one-populated CHECK — [RDR-191](rdr/rdr-191-unify-chunk-tables-enable-manifest-fk.md) Phase 4 unified the three prior per-dim `taxonomy_centroids_{384,768,1024}` tables the same way it unified T3 chunks): served through pgvector via `nexus-service` (`HttpCentroidStore`) since [RDR-155](rdr/rdr-155-pgvector-t3-consolidation.md) P4a.2. One row per topic holds the centroid vector, collection, topic_id, and label; `assign_single()` does the ANN lookup. Since RDR-225 (7.73.0) the table is partitioned by embedding model then tenant like `nexus.chunks`, so a centroid lookup reads one (model, tenant) leaf. Chroma is not a live substrate in any mode (RDR-155 P4b, shipped 2026-07-25) — the discover/rebuild centroid-write helpers go through `HttpCentroidStore` like every other centroid path.

### Centroid Lifecycle

| Operation | What happens |
|-----------|-------------|
| `discover` | Creates centroids for all topics in a collection |
| `rebuild` (`--force`) | Runs HDBSCAN on updated embeddings, matches new centroids to old via cosine similarity (`_merge_labels`), transfers operator labels and `accepted` status |
| `split` | Replaces the parent centroid with two child centroids |
| `delete` / `merge` | Removes orphaned centroid entries |

Manual labels survive rebuild via `_merge_labels`.

### Connection to the Catalog Link Graph

`nx taxonomy links --collection <col>` reads the catalog link graph and aggregates which topics are connected via document-level links. Results are stored in `topic_links` and read by the search engine via `HttpTaxonomyStore.get_topic_link_pairs()`, passed to `apply_topic_boost`, to apply the linked-topic distance boost (-0.05).

### CLI (`nx taxonomy`)

| Command | Purpose |
|---------|---------|
| `status` | Health overview: collections, coverage, review state |
| `discover` | Run HDBSCAN on a collection (auto or manual) |
| `rebuild` | Re-discover with merge strategy (preserves labels) |
| `list` | List topics with doc counts and review status |
| `show` | Detail for a single topic: terms, docs, links |
| `review` | Interactive accept/reject workflow |
| `label` | Claude haiku auto-labeling for a collection |
| `assign` | Manually assign a doc to a topic |
| `rename` | Rename a topic label |
| `merge` | Merge two topics into one |
| `split` | Split a topic into k sub-topics via KMeans clustering (`--k`) |
| `links` | Compute and persist inter-topic links from catalog |
| `project` | Cross-collection projection with `--use-icf` hub suppression ([RDR-077](rdr/rdr-077-projection-quality-similarity-icf.md)) |
| `hubs` | List topics whose projection assignments span many source collections at low ICF (RDR-077) |
| `audit` | Projection-quality diagnostics for one source collection; `--fix-doc-count` repairs `doc_count` drift |
| `reset` | Discard a collection's topics, assignments, links and centroids (documents are untouched; prompts, `--yes` skips) |
| `drain` | Assign chunks that have no topic in their collection's taxonomy |
| `acknowledge` | Record chunks the engine permanently refuses to assign (`--list`, `--remove`) |
| `validate-refs` | Scan markdown for stale collection references (RDR-081) |

### Projection quality ([RDR-077](rdr/rdr-077-projection-quality-similarity-icf.md))

`topic_assignments` also carries `similarity` (raw cosine), `assigned_at`,
and `source_collection` for projection rows. Operator guide:
[docs/exploration/taxonomy-projection-tuning.md](exploration/taxonomy-projection-tuning.md) —
threshold calibration, ICF rationale, upsert semantics, troubleshooting.

### Config (`taxonomy` section in `.nexus.yml`)

| Key | Default | Effect |
|-----|---------|--------|
| `auto_label` | `true` | Run Claude haiku labeling after `discover` |
| `local_exclude_content_types` | `["code"]` | Skip collections of these content types (read from the catalog row) in local mode |
| `local_exclude_collections` | `[]` | Skip collections whose label matches these glob patterns in local mode |

## Post-Store Hooks

Three parallel hook contracts, implemented by the `HookRegistry` class in `src/nexus/hook_registry.py`, cover the three real workload shapes for per-document enrichment that fires after a write. All three chains fire from every storage event, MCP `store_put` and CLI bulk ingest alike; consumers register in exactly one shape based on the grain of work and whether the work benefits from batched dependency calls. Registration happens in one place, `hook_registry.install_default_hooks`, called once per entry point (constructor-injected, not module-load self-registration). All use the same per-hook failure-isolation pattern (capture, persist to T2 `hook_failures` with a `chain` column distinguishing the source, never propagate).

| Shape | Register | Fire | Where it fires from | Current consumers |
|-------|----------|------|---------------------|-------------------|
| Single-document ([RDR-070](rdr/rdr-070-incremental-taxonomy-clustered-search.md)) | `HookRegistry.register_single(fn)` | `fire_single(doc_id, collection, content)` | MCP `store_put` (once per call) and every CLI ingest path (once per doc in the batch) | empty by default; reserved for future per-doc consumers that key on `doc_id` |
| Batch ([RDR-095](rdr/rdr-095-post-store-hook-batch-contract.md)) | `HookRegistry.register_batch(fn)` | `fire_batch(doc_ids, collection, contents, embeddings, metadatas)` | every CLI ingest path with the full batch; MCP `store_put` with a 1-element batch | `taxonomy_assign_batch_hook` ([RDR-070](rdr/rdr-070-incremental-taxonomy-clustered-search.md)), `manifest_write_batch_hook` (GH #1371 retry/repair, RUNFENCE completion-stamp coupling — see [Index-run fence](#index-run-fence-runfence) above). Both are flush-grain (`batch_grain = "flush"`). The chash dual-write hook that used to sit here is **retired** (RDR-187): the chunks tables are the chash-keyed store now, so there is no derived copy to dual-write; the name is guarded from ever reappearing (see Drift guard below) |
| Document-grain ([RDR-089](rdr/rdr-089-structured-aspect-extraction-at-ingest.md)) | `HookRegistry.register_document(fn)` | `fire_document(source_path, collection, content)` | MCP `store_put` (once per call) and every CLI ingest path (once per source document) | `aspect_extraction_enqueue_hook` ([RDR-089](rdr/rdr-089-structured-aspect-extraction-at-ingest.md): enqueues to `aspect_extraction_queue`, async worker drains) |

**The MCP server's own registry is a `LockedHookRegistry` too, since 7.55.3 (nexus-dgvsz).** It was a plain `HookRegistry` for as long as that was safe by construction: mcp 1.x called a sync tool body directly from its async dispatch, so every sync tool body — `store_put` included — held the one event-loop thread for its whole duration and two fires could not interleave. That is no longer true. Sync tool bodies now run off the loop (mcp 2.x does it itself: `FuncMetadata.call_fn` uses `anyio.to_thread.run_sync`; pinned by `tests/test_mcp_sync_tool_offload.py`), so short-timeout hook calls are not starved behind a multi-second tool call and answered late into a torn-down stdio transport. That makes concurrent fires of the same hook reachable from the MCP path exactly as they already were from the bulk indexer.

The batch contract exists because some enrichments collapse N dependency calls into one batched call (e.g. `taxonomy.assign_batch` issues one batched pgvector ANN query via `nexus-service` for N nearest-centroid lookups; the per-doc path issues N sequential queries). For corpus-scale ingest the difference is roughly 1000x. The single-document chain serves work that does not benefit from batching but keys on `doc_id`. The document-grain chain serves work that needs the source document boundary as a stable identity ([RDR-089](rdr/rdr-089-structured-aspect-extraction-at-ingest.md) aspect extraction, where each paper is one extraction regardless of chunk count) — its key is `source_path`, not `doc_id`, and the chain fires once per source document at every CLI ingest entry point as well as at MCP `store_put`.

`taxonomy_assign_batch_hook` reads only the batch's chunk chashes: assignment is computed and persisted server-side by `POST /v1/taxonomy/assignments/assign_from_chashes` (nexus-yu9w5), from the `chunks` rows the same flush just upserted and the `taxonomy_centroids` rows, so `contents`, `embeddings` and `metadatas` are accepted for the shared call shape and not read. One hook body covers both the bulk path and the single-document path; there is no separate single-doc taxonomy hook to keep in sync. Since 7.49.0 (nexus-r0vkh) the hook serializes against concurrent fires of itself under `LockedHookRegistry` (it had opted out in 2026-08 on the claim that per-flush chash sets share no rows, which is true of `topic_assignments` and false of `nexus.topics`, where the FK's KEY SHARE and the doc_count recount trigger put every concurrent fire on the same rows); the engine bounds its side of the call with a transaction-local `statement_timeout` and `lock_timeout` (engine-service-v0.1.125, `NX_TAXONOMY_ASSIGN_*_TIMEOUT_MS`) and retries once after a lock timeout. A bounded call that fails is recorded on the taxonomy tripwire and never fails the index write.

`aspect_extraction_enqueue_hook` is the document-grain consumer. The hook queues one task per document on the engine's `aspects` tuple queue (RDR-235; the `aspect_extraction_queue` table, its producer and its `/v1/aspects/queue/*` routes are retired, nexus-bpikw and nexus-hbnml; a stale `NX_ASPECT_QUEUE=table` logs a warning and uses the tuple queue) and lazy-spawns a daemon worker that drains the queue and invokes the synchronous `extract_aspects` extractor. The async dispatch is necessary because Critical Assumption #2 in [RDR-089](rdr/rdr-089-structured-aspect-extraction-at-ingest.md) (per-document extraction <3 s) was invalidated by the P1.3 spike (median 26.5 s, p95 38.1 s) — synchronous-inline would block the ingest path for ~25 s per document.

The ChunkBatcher-driven `nx index repo` path (nexus-nj4ch) is the one exception to "fires once per source document at the document-grain call site": there, the per-file `fire_document()` call for this hook is replaced by one flush-grain `aspect_queue.enqueue_many()` Postgres round trip per upload batch (falling back to the per-row `enqueue()` on batch failure, since one row's constraint violation aborts the whole server-side transaction). The other `fire_document` call sites (`doc_indexer.py`, `pipeline_stages.py`, and MCP `store_put` in `mcp/core.py`) are untouched and still fire the hook per document.

**Content-sourcing contract.** The document-grain dispatcher signature is `(source_path, collection, content)`. MCP `store_put` passes `content=<full document text>` literally — the text is in scope at the boundary. CLI ingest sites accumulate chunks rather than full documents and pass `content=""` as the contract signal that the hook may need to read `source_path` itself. `aspect_extraction_enqueue_hook` persists `content` to the queue row when non-empty (covering the MCP path where `source_path` is a doc_id rather than a real filesystem path) so the worker has the text without re-reading from disk; CLI rows where `content` was not in scope rely on the worker's source-path-read fallback.

**Enqueue identity & loud-failure contract ([RDR-172](rdr/rdr-172-service-mode-aspect-enqueue-silent-failure.md)).** The `doc_id` the hook forwards to the enqueue is the **catalog document id (tumbler)**, not the chunk hash. `store_put` forwards `catalog_doc_id` — the tumbler `catalog_store_hook` returns when it registers the note-backed document (`mcp/core.py`). Forwarding the chunk hash was the silent-failure bug `nexus-ov0sw`: in service mode the chunk hash is not a registered `catalog_documents` tumbler, so the queue's `doc_id` foreign key rejected it and the best-effort hook swallowed the 500. Three rules now hold. (1) **Blank `doc_id` → NULL**: the no-catalog case forwards `''`, which the service `nullIfBlank`s to SQL `NULL` (a legitimate "no reference" sentinel) and lands a `pending` row with HTTP 200. (2) **Non-blank *unregistered* `doc_id` → typed 4xx, never silent**: a non-blank id that is not a registered tumbler is a client bug (RF-8: no race); the service maps the SQLSTATE class-23 integrity violation to a typed **409** (`{"error","sqlstate"}`, body sanitised) ahead of the generic 500 (`AspectHandler.sqlState23`) — never a silent NULL coercion, never an opaque 500. (3) **Tripwire**: the enqueue stays best-effort (never blocks ingest), but the hook's internal swallow would otherwise hide a failure from `hook_registry`; it therefore persists its own `hook_failures` row (`hook_name='aspect_extraction_enqueue_hook'`, `chain='document'`) and logs `aspect_extraction_enqueue_failed`, and the `--fullstack` ingest E2E asserts **zero** such rows so the silent-total-failure class cannot regress unobserved.

**Registration order.** Pre-RDR-187, `chash_dual_write_batch_hook` was registered before `taxonomy_assign_batch_hook` — load-bearing, because chash rows had to exist before topic assignment ran. That hook is retired; `install_default_hooks` now registers `taxonomy_assign_batch_hook` before `manifest_write_batch_hook`, but the two are independent (the taxonomy hook reads only chunk chashes and the engine does the assignment, the manifest hook reads chunk metadata from the batch's own `indexed_metas`) — no ordering constraint remains in the batch chain, nor in the single-document or document-grain chains.

**Failure capture.** Per-hook exceptions are caught in the fire function, logged via structlog, and persisted to T2 `hook_failures`. The `chain` column (T2 4.14.2 migration, [RDR-089](rdr/rdr-089-structured-aspect-extraction-at-ingest.md)) carries an enum value of `'single'`, `'batch'`, or `'document'` distinguishing the chain that fired. Single-document failures store the scalar `doc_id` in the legacy column. Batch failures store a representative scalar (first id) in `doc_id`, the JSON-encoded list in `batch_doc_ids`, and dual-write `is_batch=1` for back-compat with pre-4.14.2 readers. Document-grain failures store the `source_path` in the legacy `doc_id` column (the column carries 'subject of failure' regardless of chain shape). The `nx taxonomy status` reader surfaces all three shapes and reports `affecting M document(s)` whenever a batch row is present (M > scalar count).

**Manifest-write retry and repair (GH #1371).** `manifest_write_batch_hook` is a batch-chain consumer (flush-grain), best-effort by the same never-propagate contract as every other hook — not a separate file-grain mechanism outside the chains above. It writes the `document_chunks` linkage + the `chunk_count` cache, and since nexus-5xn3k.4 it also carries the RUNFENCE completion stamp when the batch's producer asserts file-atomic completeness (`manifest_complete` kwarg — see [Index-run fence](#index-run-fence-runfence) above). A connection-class failure to the catalog engine-service (transient `httpx` transport/timeout errors, including chained causes) retries with a short bounded backoff (`nexus.retry._manifest_write_with_retry`: up to 3 retries, 0.5s/1s/2s, ~3.5s worst case) before falling back to the swallow-and-log path; a real 4xx or application error still fails on the first attempt. Failures that exhaust the retry are recorded in a process-local collector (`mcp_infra.get_manifest_write_failures`) instead of only reaching a structlog WARNING, so `nx index`'s end-of-run summary can surface `WARNING: catalog manifest write failed for N document(s)` with a pointer to `nx catalog reconcile`, which rebuilds the manifest of a document that has no rows from T3 chunk metadata (`content_hash` match, char/line-span ordering) and marks one that has some rows for re-index. A separate collector, `mcp_infra.get_complete_refusals()`, tracks the RUNFENCE-specific case — manifest rows written correctly but the fail-closed completion stamp refused — fed from both the batched-ride path and the per-doc `_stamp_index_run_complete` fallback production actually takes. Before the GH #1371 fix a persistent connection blip during indexing left `chunk_count > 0` documents with zero manifest rows, silently invisible to catalog-aware retrieval.

**Combined write supersedes the two-call shape on the ChunkBatcher flush path (nexus-wxjr6/kl2z6, engine v0.1.69+).** The paragraph above describes the general flush-grain shape — chunks upserted, then `manifest_write_batch_hook` fires a *separate* `write_manifest_many` POST — and that shape is still exactly what every other batch producer uses (`doc_indexer.py`, the exporter, `pipeline_stages.py`, MCP `store_put`). The ChunkBatcher-driven `nx index repo` flush path (code/prose/pdf ingest through that route) is the one exception: `_batch_flush` now calls a single combined `POST /v1/catalog/manifest/write_many` carrying chunks + docs + `complete` + `sweep=true` in one request, landing each doc's chunks and manifest atomically in one per-doc engine transaction — and `manifest_write_batch_hook` is explicitly excluded from that flush's `fire_batch` dispatch (`HookRegistry.fire_batch`'s `skip_hooks=` param) so the manifest is never double-written. **Scope of the atomic shape:** it covers only WHOLE-document flushes on this path — `_build_combined_write_payload` defends the invariant that every doc in a ChunkBatcher flush includes position 0 (raising `_CombinedWritePositionZeroViolation` rather than silently routing around it if that invariant is ever violated), because ChunkBatcher's own producer guarantees file-atomic flushes by construction. Continuation-sliced documents — a batch whose first chunk is NOT position 0, e.g. a document streamed across multiple flushes by a producer other than ChunkBatcher — never enter this path at all; they take the old two-call append path via `_manifest_write_loop` (the same function backing `manifest_write_batch_hook` for every still-two-call caller) and retain the pre-existing non-atomic window until nexus-7t86z (open) closes it. The `nx index repo` oversize fallbacks (`code_indexer`, `prose_indexer`, and the PDF path in `indexer.py`: a file whose chunks alone exceed one ChunkBatcher batch) no longer use that shape either (RDR-223 P2.4, nexus-z0o2p.14): a file with a catalog document writes through `MultiBatchDocumentWriter` (`nexus/oversize_write.py`), chunks and owner rows in the same request, so a client killed partway leaves no chunk without an owner; `manifest_write_batch_hook` is excluded from that file's `fire_batch` for the same reason. A run with no ChunkBatcher (a non-HTTP T3, the in-memory test topology only) keeps the old upsert there. A file with no catalog identity is written on neither path (RDR-223, nexus-z0o2p.20): `nx index repo` refuses it before chunking (`_refuse_identity_less_files`; a cause per file, a named drop in the run summary and in `nx index failures`), and the flush writes none of its chunks if one is staged anyway. The old ownerless fallback stored them where `live(c)` hid them. Sweep accounting (`swept`/`sweep_skipped`/`sweep_detail`) comes from the engine's own response now, not a local before/after chash diff. Design memo: T2 `nexus/design-kl2z6-combined-write`.

**Drift guard.** `tests/test_hook_drift_guard.py` uses `ast.walk` to detect any ImportFrom, Attribute, or bare-Name reference to a guarded hook outside the explicit allowlist. Two guards: `GUARDED_NAMES = {taxonomy_assign_batch_hook}` (allowlist `mcp_infra.py` + `hook_registry.py`); `DOCUMENT_HOOK_GUARDED_NAMES = {aspect_extraction_enqueue_hook}` (allowlist `aspect_worker.py` + `hook_registry.py`). A third, separate check (`RETIRED_HOOK_NAMES = {chash_dual_write_batch_hook}`) asserts the RDR-187-retired chash dual-write hook never reappears anywhere in `src/` at all — no allowlist, because the chunks tables are the chash-keyed store and there is no derived copy left to dual-write. String literals, comments, and docstrings are ignored by all three checks. Adding a new per-document or batch enrichment registers through the appropriate `HookRegistry.register_batch` / `register_document` entry point (wired at `install_default_hooks`); a regression where a new module imports a hook directly fails CI. A separate runtime test `test_index_pdf_fires_document_hook_exactly_once` (in `tests/test_doc_indexer.py`) drives a sample PDF through `index_pdf` with a counting probe hook registered, asserting the document-chain fires exactly once per source document — pinning the runtime invariant the AST count guard alone cannot.

**Out of scope by design** ([RDR-095](rdr/rdr-095-post-store-hook-batch-contract.md) Decision Rationale, intentional non-twins of the batch-hook pattern):

- Three catalog-registration mechanisms (`_catalog_store_hook` in `commands/store.py`, `_catalog_pdf_hook` in `pipeline_stages.py`, `indexer.py:250` ad-hoc registration) each capture different per-domain metadata: knowledge curator + doc_id for ad-hoc store; corpus curator + file_path + author + year + chunk_count for PDFs; repo owner + rel_path + source_mtime + file_hash for repo files. Consolidating would either lose information or branch internally on origin. Three legitimate per-domain registrations, not three copies of the same hook.
- `_catalog_auto_link` reads T1 scratch entries tagged `link-context` that agents seed before calling MCP `store_put`. CLI bulk ingest has no equivalent pre-declaration semantics; it uses entirely separate post-hoc linkers in `catalog/link_generator.py` (`generate_citation_links`, `generate_code_rdr_links`, `generate_rdr_filepath_links`). MCP-only auto-linking is intentional path-shape coupling.

The partial-commit failure mode (a batch hook commits an early sub-step then raises before completing) is documented in [RDR-095](rdr/rdr-095-post-store-hook-batch-contract.md) Failure Modes. The framework captures the doc_id list and exception per hook invocation; per-sub-step capture is hook-internal, not framework-level. A future RDR can introduce a `record_partial_progress` helper if a consumer needs it.

## T2 Domain Stores

`src/nexus/db/t2/` is a Python package split into nine domain-specific
stores. Each store is an HTTP client (`Http*Store`) against the
engine's Postgres — the SQLite twins that used to own tables in a
shared `memory.db` were deleted in RDR-158 P4 (nexus-i711w), and the
engine's Postgres is the single write arbiter. Cross-store contention
tuning (`busy_timeout`, WAL single-writer serialization, the daemon
dispatch retry of [RDR-129](rdr/rdr-129-t2-daemon-serving-path-cross-store-contention.md) B1/B2) died with that substrate.

| Store             | Class                       | Attribute              | Responsibility                                                             |
|-------------------|-----------------------------|------------------------|----------------------------------------------------------------------------|
| Memory            | `HttpMemoryStore`           | `db.memory`            | Persistent notes, project context, full-text search, access tracking, TTL  |
| Plans             | `HttpPlanLibrary`           | `db.plans`             | Plan templates, plan search, plan TTL                                      |
| Taxonomy          | `HttpTaxonomyStore`         | `db.taxonomy`          | HDBSCAN topic discovery, centroid ANN assignment, merge strategy, review workflow ([RDR-070](rdr/rdr-070-incremental-taxonomy-clustered-search.md)) |
| Telemetry         | `HttpTelemetryStore`        | `db.telemetry`         | Relevance log (query/chunk/action triples), retention-based expiry         |
| Chash index       | `HttpChashIndex`            | `db.chash_index`       | **RETIRED (RDR-187)**: the PG table `nexus.chash_index` is DROPPED as of engine v0.1.51 — it was the router remnant of the split-store architecture. `chash_alias`, the legacy-reference resolver that briefly succeeded it, is itself **retired** (nexus-lgdel.l1, 2026-08-16) — a legacy 32-hex reference is no longer resolvable at all. The client store class remains only as a shim until the final `/v1/chash/*` 410 flip (nexus-piwya.11) — its own `delete_collection` method was deleted at nexus-lgdel.l2, the last remaining no-op that route ever served. Historical: global chash → (collection, doc_id) lookup, dual-written at every T3 upsert site ([RDR-086](rdr/rdr-086-chash-span-resolution.md) Phase 1) |
| Document aspects  | `HttpDocumentAspectsStore`  | `db.document_aspects`  | Per-document structured aspects (problem, method, datasets, baselines, results, extras) keyed by `(collection, source_path)`; a stored write removes the document's other rows it can see, so a document normally holds one row per `doc_id`, but duplicates written earlier remain until `nx enrich aspects-duplicates --apply` (nexus-bocft); populated by the async aspect-extraction worker ([RDR-089](rdr/rdr-089-structured-aspect-extraction-at-ingest.md) P1.1) |
| Aspect queue      | `HttpAspectQueue`           | `db.aspect_queue`      | Producer of the engine's `aspects` tuple queue that feeds the aspect-extraction worker (`enqueue`, `enqueue_many`, `tuple_counts`); the worker claims tasks with leases, and the engine returns a crashed worker's lapsed claims ([RDR-089](rdr/rdr-089-structured-aspect-extraction-at-ingest.md) follow-up) |
| Document highlights | `HttpDocumentHighlightsStore` | `db.document_highlights` | Per-document DEVONthink highlight / mention markdown notes, keyed by catalog tumbler (`doc_id`); populated by `nx dt index --highlights` ([RDR-139](rdr/rdr-139-devonthink-mcp-semantic-linking-sync.md) Layer E). Deliberately separate from `document_aspects`: free-text highlights must not contend with the aspect worker's whole-row overwrite or its confidence gate |
| Tuple space       | `HttpTupleStore`             | `db.tuples`             | Linda tuple space (`out`/`rd`/`in`/`ack`/`nack`/`renew`/`release`/`registry`/`subspace_list`/`subspace_stats`) over `/v1/tuples` ([RDR-205](rdr/rdr-205-linda-tuple-space-over-postgres.md), [RDR-206](rdr/rdr-206-tuple-claim-renew-and-reply-in-ack.md), [RDR-211](rdr/rdr-211-board-queue-and-lock-tuple-templates.md)). See [Tuple space](#tuple-space-rdr-205-rdr-206-rdr-211) below and [Tuple Space](tuple-space.md) for the full reference |

`T2Database` is a composing facade: it constructs the nine stores in
order (memory → plans → taxonomy → telemetry → chash_index →
document_aspects → aspect_queue → document_highlights → tuples), re-exposes the memory-domain public
methods as thin delegates for backward compatibility, and runs
cross-domain operations like `expire()` over all of them. The
chash_index, taxonomy, document_aspects, aspect_queue, and tuples
domains are accessed directly via their attributes -- no facade
delegates exist for them. The facade holds no connection of its own;
every operation runs through a specific domain store's HTTP client.

**Preferred call style for new code**:

```python
db = T2Database(path)
db.memory.search("fts query", project="myproj")   # domain method
db.plans.save_plan(query, plan_json)               # domain method
db.telemetry.log_relevance(query, ...)             # domain method
```

Existing call sites that use `db.search(...)`, `db.save_plan(...)`,
etc. continue to work via facade delegation -- no migration required.

### Tuple space ([RDR-205](rdr/rdr-205-linda-tuple-space-over-postgres.md), [RDR-206](rdr/rdr-206-tuple-claim-renew-and-reply-in-ack.md), [RDR-211](rdr/rdr-211-board-queue-and-lock-tuple-templates.md))

A Linda tuple space over Postgres — `out`/`rd`/`rdp`/`in`/`inp`/`ack`/`nack`/`renew`/`release`/`wait`/`registry`/`subspace_list`/`subspace_stats`/`park_stats` under `/v1/tuples` (`renew` and `ack`'s optional `reply` are RDR-206; `release`, `wait`, and `park_stats` are RDR-211). This subsection covers the engine internals: the schema, the claim SQL, park/wake, and the sweep. RDR-211 also adds three generic coordination templates alongside the mailbox template -- a broadcast board, a shared work queue, and a mutual-exclusion lock (RDR-220 then added `board/ci/<topic>` for CI status posts, and RDR-235 the literal `aspects` queue; the RDR-205 ledger template was retired by nexus-onjvw and the RDR-208 directory template by nexus-hczdo.2.1; bead nexus-mm7xj then added the engine-only `notice/memory/<project>`, and RDR-265 the literal `session/state`, eight templates in all) -- and a per-template `lock: true` flag (set on the `lock/<resource>` template only) that moves the tuple's own expiry to now-plus-retention on claim and renew, ahead of the lease clamp, and refuses `ack` on that claim (naming `release` instead), since a consumed lock row would otherwise be unobtainable until the sweep purges it; see [Tuple space](tuple-space.md) for the full template reference. The Python client is `db.tuples` / `HttpTupleStore` (the ninth row in the table above); its `nx tuple` CLI and `tuple_*` MCP tools are documented in [CLI Reference](cli-reference.md#nx-tuple) and [MCP Servers](mcp-servers.md#tuple-space-t2-rdr-205-rdr-206). See [Tuple space](tuple-space.md) for the full operational reference covering both halves.

**Three tables** (`tuples-001-baseline.xml`, `tuples-002-sweep-indexes.xml`), two RLS-scoped, one not:

- `nexus.tuples` — the space itself. `ENABLE`+`FORCE ROW LEVEL SECURITY` with a `tenant_isolation` policy (`tenant_id = current_setting('nexus.tenant', true)`, both `USING` and `WITH CHECK`), the same shape every other tenant-scoped table in this schema uses. `autovacuum_vacuum_scale_factor = 0.01` (the first per-table storage parameter in the changelog — claim/ack/nack/expire churn warrants reclaiming well before the 20% default). Two nullable columns ride engine-service-v0.1.163: `sender_session` (tuples-008, the writer's minted T1 session, stamped on INSERT and on an ack's reply row; a claim, not authentication, JDR-002) and `claimed_at` (tuples-009, when the current claim started; set by the claim, untouched by renew, cleared with `claim_id`). A third, `available_at` (tuples-010, RDR-235 E1), rides engine-service-v0.1.169: the database-clock instant before which the row cannot be claimed, stamped by `out delay_s` and `nack retry_after_s`, cleared with `claim_id`. A fourth, `dirty` (tuples-011, RDR-235 E4; NOT NULL DEFAULT FALSE), rides the same cut: set by `out mode=replace` on a claimed row (live or lapsed), honoured by `ack` (which then returns the row to available instead of consuming it), cleared wherever a claim starts or ends.
- `nexus.tuple_claim_log` — append-only `claim`/`ack`/`nack`/`expire`/`dead` audit trail, one row per transition. Same RLS shape and storage parameter as `nexus.tuples`. `tuple_id` is a nullable FK to `nexus.tuples(id)` `ON DELETE SET NULL` — a purged tuple's log rows survive it, denormalizing `subspace`/`template` onto each row so it reads standalone after that.
- `nexus.tuple_tenants` — sweep-cursor bookkeeping, one row per tenant that has ever called `out`, upserted at write time, or created an identity (RDR-253: the first identity create registers the tenant, so the identity retention arm below reaches a tenant with no tuple traffic). **No RLS**, same posture as `service_tokens`/`install_pings`: it names tenants and holds no tenant-owned data, and the sweep that reads it must see every tenant's row in one enumeration, not one tenant's RLS-scoped slice.

**The claim statement.** `TupleRepository.claimOnce` runs, per attempt, one `SELECT ... FOR NO KEY UPDATE SKIP LOCKED LIMIT 1` against the row-life availability predicate (`consumed_at IS NULL AND expires_at > now() AND claim_state IS DISTINCT FROM 'dead' AND (claim_state IS NULL OR lease_until < now()) AND (available_at IS NULL OR available_at <= now())`, the last arm since RDR-235 E1), then an `UPDATE` setting `claim_state`/`claimant`/`claim_id`/`lease_until`, then an `INSERT` into the claim log — one tenant-scoped transaction. `FOR NO KEY UPDATE` rather than a plain `FOR UPDATE`: the update touches no key column, and the weaker lock lets the claim log's FK coexist without a lock upgrade inside the transaction (mirrors `AspectRepository.claimNext`'s shape, not its `claimBatch`, whose repeated-single-claim loop is a different shape from this bounded dead-letter re-run). A candidate whose own lease has lapsed is released and re-selected in the same pass, up to `NX_TUPLE_CLAIM_PASSES` (default 8) passes before the call gives up and returns the probe result.

**The waiter.** `TupleWaitRegistry` holds one `ReentrantLock`+`Condition` per live `(tenant, subspace)`, in a concurrent map. `out` signals the group for its subspace only after its own transaction commits — never from inside it, and never any other subspace's waiters. A blocking `rd`/`in` registers before its first query (so a write landing between that query and the first park is never lost), then loops: query, release the connection, park until signalled or a one-second timer, repeat. Each group carries a monotonic generation bumped on every `signalAll`; a waiter compares its own last-observed generation on entry to close the lost-wakeup window between registration and the first park. Per-claimant and engine-wide park caps (`ParkCapExceededException`) are checked only at the moment of actually parking, never against a call whose own first non-blocking probe already found a match.

**The sweep, beside the token loop.** A second task on the same `sweepScheduler` that runs the T1 crash-safety token sweep (`NexusService.runScheduledSweep`), at the same `SWEEP_INTERVAL_HOURS` (six), sharing that scheduler's single thread. It enumerates `nexus.tuple_tenants` directly (a plain `DataSource`-backed `DSLContext`, not through `TenantScope` — the table carries no RLS and the enumeration runs before any tenant is chosen), least-recently-swept first, and runs three arms per tenant against a shared per-tenant batch cap split into per-arm shares — release lapsed claims, purge expired/consumed-past-retention tuples, purge old claim-log rows — so a large backlog in one arm can no longer starve the other two within the same visit. A fourth arm, identity retention (RDR-253: tombstoning ephemeral and delegated identities 30 days after they end; a delegated one also 30 days after it lapses, with or without a `gone` verdict; an ephemeral whose holder lapsed 30 days after the verdict or, with none, 30 days after the lapse; a released ephemeral 30 days after its release; and pruning binding rows older than 180 days in batches), runs outside that batch-share split, bounded per pass, and its failure is contained like the others'. It skips an identity it cannot lapse or remove; after three in a row, or a statement timeout, that step stops, the arm fails for the tenant, and the next pass starts after that identity. A tenant is stamped `last_swept_at = now()` only when every arm finishes cleanly; a cut-short tenant keeps its old stamp and sorts first next run. See [Tuple space § The sweep](tuple-space.md#the-sweep) for the exact env vars, defaults, and the incomplete-cause classification.

### Authentication: static token vs self-minted data tokens (conexus RDR-005 2a)

Every HTTP storage client (T1 `HttpScratchStore`, the nine T2 `Http*Store`
classes via `RefreshableHttpStoreMixin`, T3 `HttpVectorClient`, and the
catalog client) presents an `Authorization: Bearer <token>` header on every
call. By default that token is the static `service_token` credential
(`nx config set service_token`) or a supervisor-published lease token —
unchanged since RDR-152. When a `mint_token` credential is configured
(`nx config set mint_token`, a `scope=mint`/`scope=mint-locked` bearer),
`nexus.db.data_token.DataTokenManager` self-mints a short-TTL `scope=data`
token per `(base_url, tenant)` (`POST /v1/data-tokens/mint`, cached and
refreshed below a 20%-of-TTL threshold or on a 401) and every client
presents THAT instead — a client-held resolution seam, not a per-call-site
change. This is the client half of RDR-005's staged cutover: conexus's edge
forwards the client's `Authorization` header on `/v1` unvalidated (conexus
`conexus-qomd`, reported 2026-10-15), so a `mint_token`-configured
client presents its OWN credential's data token end to end and the engine
validates it. The edge's earlier posture, stripping the header and injecting a
shared per-tenant credential (RDR-005 2a's variant-3 posture), is no longer what a
`/v1` call meets. Unconfigured installs (the default, local mode included) see
zero behavior change. A mint failure with `mint_token` configured never
falls back silently to the static token — it fails loud
(`DataTokenMintError`), since a half-provisioned install must surface.

**`mint_token` and `mint_tenant` travel as a pair** (nexus-ssqk9). Every
`Http*Store` defaults its own `tenant` constructor kwarg to
`DEFAULT_TENANT = "default"` — but a real `scope=mint-locked` credential is
bound server-side to whatever tenant the operator issued it under (e.g.
`"nexus"`), and `DataTokenHandler` 403s the mint the instant the request
body's `tenant` field differs from that bound tenant. `mint_tenant`
(`nx config set mint_tenant <tenant>` / `NX_MINT_TENANT`) lets an operator
name the credential's real bound tenant once; `DataTokenManager._mint` then
sends `mint_tenant` (when configured) as the mint body's `tenant` field
INSTEAD OF the caller-passed tenant — every store's own tenant-scoped cache
key and `X-Nexus-Tenant` header convention are unaffected, only the wire-level
mint body changes. A 403 from a mint-locked credential names both the
configured/requested tenant and the remedy (`nx config set mint_tenant
<tenant>`) in the raised `DataTokenMintError`, rather than only relaying the
server's own error text. `mint_tenant` is not itself a secret (a tenant
slug, not a bearer) — it displays unmasked from `nx config get`/`nx config
list`, unlike every other `CREDENTIALS`-registry entry.

The mint round trip additionally carries a small bounded retry (max 3
attempts, 1s/2s backoff, honoring a server `Retry-After` when present) on
the transient gateway/rate-limit statuses `{429, 502, 503, 504}` —
`MintRateLimiter` genuinely 429s under load — deliberately never touching
the shared `nexus.rate_brake` brake (that brake coordinates bulk-write
workers; a mint is a single infrequent auth round trip). `nx doctor`'s
mint_token check routes through `DataTokenManager`'s process-wide singleton
(never a throwaway instance), and its success line reports which of three
things happened (minted a fresh token, reused an in-process cached one, or
reused one borrowed from the cross-process lease file — see below) plus
the granted TTL.

**Cross-process lease-file cache (nexus-9c7t9).** The in-process cache
above solves residue/rate-limit pressure only WITHIN one long-lived
process (the MCP server); every short-lived `nx` CLI subprocess used to
start with an empty cache and mint fresh, so five or more back-to-back `nx`
invocations in one minute exhausted the engine's `MintRateLimiter` default
burst (5 per credential+tenant per minute) and failed loud. Fixed by
mirroring the lease-file precedent in `nexus.db.t1`
(`publish_t1_session_lease` / `read_t1_session_lease`): every successful
mint also (best-effort) persists the short-TTL DATA TOKEN — never the mint
credential — to `~/.config/nexus/data_token_lease.<key>`, where `<key>` is
a filesystem-safe digest of `(base_url host:port, tenant)`. Mode `0600`,
atomic temp-file + `os.replace` publish. On a genuine in-process cache MISS
and also on a refresh-due-but-still-cached entry,
`DataTokenManager.bearer_for` reads the lease file BEFORE minting, accepting
it only when its format version, tenant, and base-url digest all match AND
it is not yet refresh-due for the reading manager (each manager draws its
own refresh point once, 15% to 25% of the TTL remaining, so borrowers of one
lease do not come due together); a refresh-due entry adopts only a sibling's
remint (a different token that expires later) and otherwise mints under the
host's mint lock, so one process per host mints. A refresh that fails while
the cached token is still valid keeps that token (one mint attempt, no retry
sleep) and waits a jittered 15 to 45 seconds; any other state (absent,
corrupt, foreign, stale) is a clean miss and the manager mints as before. A lease-write failure is logged as a warning and
NEVER fails the mint — the lease is an optimization, the mint is the
source of truth. `invalidate()` (the 401 self-heal path) removes the lease
file alongside the in-process entry, best-effort. A mint also removes up
to 8 leases whose `expires_at` is more than 5 minutes past (nexus-4gmw8),
each under its same-key `data_token_mint_lock.*`, so a lease for an
endpoint that never returns does not stay for ever. `nx uninstall` removes
every `data_token_lease.*` file unconditionally (not gated on
`--remove-data`), alongside the managed credentials.

Cold mints are serialised per host. A miss, or a refresh-due entry with no
fresher sibling lease, mints under a per-key `flock` on
`data_token_mint_lock.<key>` (nexus-nnr26; the key is the lease's digest),
and re-reads the lease file after taking the lock, so one process per host
mints and its siblings adopt the result. The lock covers only that
miss-then-mint section, never a read of the lease. The lease file itself
is still published with atomic temp-file + `os.replace`, so a reader sees
the old file or the new one, never a torn one. `MintRateLimiter`'s burst of
5 remains the engine-side backstop for hosts that share one credential
across machines.

Practical effect: a real `nx` CLI subprocess always has an empty
in-process cache, so it either mints fresh (the very first invocation
after boot, or after the lease has gone stale) or borrows the lease file a
prior invocation published — `nx doctor`'s success line distinguishes
"reused the cached (lease file)" from "reused the cached (in-process)"
(observable only inside one long-lived process, e.g. the MCP server) and
"minted a fresh". Consequences of the residual scope, measured at
nexus-rftfs and narrowed by nexus-9c7t9: the engine still sees roughly one
short-TTL `scope=data` row per (endpoint, tenant) per TTL window rather
than per invocation (the nexus-lgiqw residue class shrinks accordingly),
and `MintRateLimiter`'s burst ceiling now only binds a genuine COLD-START
STORM (many `nx` processes launched concurrently before any lease exists)
rather than ordinary sequential CLI usage.

### Request correlation (RDR-167)

One id ties a client operation to the engine lines it causes.

The client mints it in `nexus.correlation`, which keeps it in one `ContextVar` (a Python variable whose value is separate for each thread and async task) as 32 lowercase hex characters. It binds a fresh id in the `nx` group callback and in the MCP `tools/call` middleware. When the invocation or call ends it resets by token: `bind` returns a token, and handing that token back to `reset` restores whatever was bound before. A structlog processor (a function in the logger's chain that edits each event before it prints) writes the id on every line emitted while it is bound.

Six modules call `client_identity_headers()` and put the id on the wire as `X-Correlation-ID`: the T3 client; the shared HTTP store client (`_refreshable_client.py`, which the T2 stores, the catalog client and the pipeline client all use); the token store; the scratch store; and the cloud export and cloud import clients. The scratch and token stores bake their headers into one long-lived `httpx.Client`, so a request hook (an httpx callback that runs on each request before it is sent) sets or removes the header per request.

The pools that carry engine calls for `nx index repo` (`nx-index`, `nx-flush`, the PDF pipeline's three stage threads and `aspect-enqueue`) submit through a fresh `copy_context().run`, which runs the function inside a copy of the caller's context so the worker thread sees the caller's id. `tests/test_correlation_indexer_pools.py` pins that in four files. A worker started without it carries no id and the engine makes one.

`AuthFilter` is the seam at the engine, the same filter that already resolves the per-request principal. At the top of `doFilter` it accepts the inbound header when the whole value matches `[A-Za-z0-9._-]{1,64}` (`CorrelationId.acceptOrGenerate`) and otherwise generates `nxe-` plus 32 lowercase hex characters, sets it on the response, and puts `correlation_id` in the SLF4J MDC (the per-thread key and value map that Logback can print on every line). The tenant goes in once the bearer token resolves and the session once it is verified, each through `LogText.mdcValue`, which escapes control characters, space, `[`, `]` and `=`; routing keeps the raw values. A `finally` writes the `event=request_failed` line and then clears the MDC and the `RequestContext`, so no early 401 or 403 return and no throwing handler leaves a value behind. `logback.xml` prints `[cid=... tenant=... session=...]` between the logger name and the message, after the date, time and level that the supervisor's log readers anchor on.

The engine escapes at the log sink, so no value a client chose can start a log line (nexus-dngtz.1.11). The pattern in `logback.xml` is `%d{ISO8601, UTC} %-5level [%threadSafe] %logger{36} [cid=... tenant=... session=...] - %msgSafe%n%exSafe`, with three conversion rules (`conversionRule` maps a pattern word to the Logback class that renders it) for `SafeMessageConverter`, `SafeThrowableConverter` and `SafeThreadConverter` in `dev.nexus.service.log`. They write control characters as `\xNN` or `\uNNNN` through `LogText.lineSafe`, which does not double a backslash because call sites have already escaped their own values; a multi-line message prints on one line, and a stack trace keeps its frames on their own lines. Three paths that bypass Logback are covered too: `LineSafeFormatter` on the `java.util.logging` console handlers (Liquibase and the JDK HTTP server; the same text as the JDK's `SimpleFormatter` when nothing needs escaping, for a throwable that does not override `toString`), `LineSafeUIService` on Liquibase's UI channel (the PostgreSQL error text of a failed changeset), and a default uncaught-exception handler that logs `event=uncaught_exception` through SLF4J. Each converter has a `reflect-config.json` entry and is initialized at native-image build time; the native smoke checks the result with two probes (a path value the call site escapes, and a collection name only the sink escapes), and that check is pending until the 0.1.195 release smoke.

The client readers in `readiness.py`, `storage_service_daemon.py` and `health.py` accept a schema-migration marker only as the first token of the message, which is the text after the pattern's `] - ` up to the first space, and only from the logger that writes it; they cut a displayed reason at the first literal `\x0a` or `\x0d`. An `nx` client reading an older engine's log has the anchoring but not the sink. Not covered: bare `Running Changeset:` lines, secret masking of `java.util.logging` and Liquibase UI output (it predates this), bidirectional format characters, a client-typed literal `\x0a`, and anything written straight to `System.out` or `System.err`, which bypasses the sink (the engine's own code writes none outside its trust-anchors mode, by a code search with no test; libraries and native code such as ONNX Runtime can). The full text is RDR-167, Technical Design (Log sink, Reader contract).

The `nxe-` prefix lets a probe that sends a valid id P (without that prefix) tell four outcomes apart from the echo: an echo equal to P is a pass-through; one that starts with `nxe-` means the engine received no valid header (stripped, or replaced by an invalid value); any other value is an overwrite; no echo is a response strip. `nx doctor --probe-edge` (RDR-167 Phase 2) sends such an id on its keyed POST and reports the outcome as its own row, which never changes the probe's exit code. No echo also fits an engine without Phase 1, so a response strip is read against the engine's version.

What the id does not cover: the five contexts outside `AuthFilter` (`/health`, `/livez`, `/version`, `/v1/status`, `/v1/install-ping`), the two engine threads that fan a request out (`PgVectorRepository`'s search arms and `CceEmbedder`'s embed batches), which print `-`, and a request that succeeds, for which the engine writes no line of its own. On the client, the fan-out pools in `search_engine.py` and the pools outside the four above carry no id, and a long-lived `nx` daemon command carries one id for its whole process. For the operator-facing description (what the lines look like, why the client's own failure line needs `nx -v`, how to join the two logs) see [Configuration § Logging](configuration.md#correlation-id-across-the-client-and-the-engine-rdr-167). `request_id` on the `keyed_sweep_*` lines is RDR-222's idempotency key and is a different identifier.

### Dev-checkout production-write guard (nexus-a2qhz)

Three incidents (2026-08-19, 2026-08-21 x2 — recorded on the bead) reached
Sam's live production T2/T3/catalog substrate from a dev-checkout process
running OUTSIDE pytest's `_pin_t2_substrate` autouse fixture: a `uv run
python -c` probe, a deliberate arc-end MVV write, and a scratchpad
verification script that imported `tests._catalog_fixture_ops` from
outside `tests/`. None were carelessness — the fixture only defends code
that lives under `tests/`, and any script, REPL, or one-off invocation
that imports nexus (or a test helper that imports nexus) from anywhere
else silently inherits whatever the ambient config resolves to.

The design (locked by the bead's three recorded incidents): gate WRITES
with an explicit opt-in, fail loud naming the opt-in, never a silent
cwd-based redirect. `nexus.db.service_endpoint.guard_production_write` is
the one function every HTTP storage client's write path calls:
`RefreshableHttpStoreMixin._send` for every non-`GET` verb (the T2 domain
stores and the catalog client, which share this one transport),
`http_vector_client._post` for T3's write-shaped endpoint suffixes
(`store-delete`, `update-metadata`, `upsert-chunks`, the
`gc/*` mutation routes), and — since neither rides the mixin, each being a
bespoke bearer-header-baked client — `HttpTokenStore._post` and
`HttpScratchStore._post` (T1) call it directly. Reads are never guarded.

**Detection is import-based, never cwd-based.** The scratchpad-script
incident's danger came from an IMPORT resolving nexus's package to the
checkout's editable install while the script's OWN cwd was a scratchpad
directory entirely outside the checkout — a cwd check would have missed
it. `service_endpoint._dev_checkout_root` walks up from
`service_endpoint.py`'s own resolved file looking for an ancestor that is
both a git checkout (`.git` — a directory for a plain clone, a file for a
worktree) and carries a `pyproject.toml` naming the `conexus` project. An
installed generation (`<tools>/gen-*/.../site-packages/nexus/...`) or a
plain `uv tool install` copy has no such ancestor at any depth, since
nothing under `site-packages` ships a `pyproject.toml` — Sam's real
installed `nx` never trips this, regardless of env state. Cached per
process (the checkout root cannot change for the life of the
interpreter). **Known limit**: a copied tree with NEITHER a `.git` nor a
`pyproject.toml` ancestor at any depth (e.g. a Docker build stage that
`COPY`s `src/` without git metadata) is not detected as a dev checkout —
undocumented territory this guard does not cover, tracked as a residual
rather than fixed here.

**Every dev-checkout write is refused unless the opt-in carries a
reason** — there is deliberately no other exemption. An earlier revision
of this guard treated an explicit `NX_SERVICE_URL` / `NX_SERVICE_HOST` /
`NX_SERVICE_PORT` / `NX_SERVICE_TOKEN` as proof the endpoint was
"pinned," reasoning that a real local supervisor and a test engine both
resolve to `http://127.0.0.1:<port>` and can't be told apart by string —
so an EXPLICIT env var must mean the caller knows what they're doing.
That heuristic was defeated by conexus's own documented cloud onboarding
(`docs/getting-started.md`, `docs/managed-onboarding.md`): both instruct
`export NX_SERVICE_URL=https://api.conexus-nexus.com`, a permanently
exported shell variable — exactly the shape every one of the three
recorded incidents ran under. An exported env var cannot distinguish "a
fixture pinned an ephemeral endpoint for this one process" from "this
shell always points at the operator's live service," so it is no longer
consulted at all. `NX_ALLOW_PROD_WRITE` (`service_endpoint.PROD_WRITE_OPT_IN_ENV`)
must carry an actual reason string — a bare `"1"` (the retired spelling)
or any other boolean lookalike (`0`/`true`/`false`/`yes`/`no`,
case-insensitively) is refused exactly like an unset var
(`_OPT_IN_BOOLEAN_LOOKALIKES`), so the intent stays greppable rather than
inviting a reflexive `=1` export — two of the bead's three recorded
incidents were AI subagents doing exploratory scripting, and a fix-it-
style message ("just set this flag") would have handed them exactly that
reflex. `ProductionWriteGuardError`'s message is a stop-and-verify
prompt: it states the target is presumed to be the operator's real, live
store, that the write must be deliberate and reviewed, and that the
reason must be named in the opt-in itself.

pytest's own suite is exempt via an IN-PROCESS override, never an env
var: `tests/conftest.py`'s autouse `_exempt_pytest_from_production_write_guard`
fixture calls `monkeypatch.setattr(service_endpoint,
"_test_only_opt_in_reason", "<reason>")` (the module also exposes
`set_test_only_opt_in_reason_for_tests` as a setter for the same attribute)
— `service_endpoint._opt_in_reason()`
checks this module attribute FIRST, before ever reading the real
`NX_ALLOW_PROD_WRITE` env var. An earlier revision used
`monkeypatch.setenv("NX_ALLOW_PROD_WRITE", ...)` instead, which DOES
mutate the real process `os.environ` for the test's duration — any
subprocess a test spawns via `env=os.environ.copy()` silently inherited
the exemption regardless of whether that subprocess's OWN substrate was
correctly pinned (a test that spawns the real dev-checkout `nx` as a subprocess to
perform a genuine T1 write is exactly this shape). The
in-process override cannot leak into a subprocess's environment at all,
so a test spawning a real dev-checkout subprocess that needs the guard's
actual accept path must now forward the REAL `NX_ALLOW_PROD_WRITE` env
var into that subprocess explicitly, exactly like it already does for
`NX_SESSION_ID` / `NX_T1_ALLOW_SHARED_FALLBACK`. Covers the engine-backed
`t2_service_env` fixture, a fake local `HTTPServer`
(`tests/db/test_refreshable_client.py`), and an explicitly pinned
`base_url` alike, since all three would otherwise be refused. A test that
wants to exercise the guard's OWN refusal logic
(`tests/db/test_production_write_guard*.py`) resets the override
(`monkeypatch.setattr(..., None)`) for its own duration — the same
"a later call on the same fixture instance wins" contract as
`_isolate_config_dir`.

Every ACCEPTED opt-in is logged at WARNING
(`guard_production_write.opt_in_accepted`, naming the endpoint, the
checkout root, and the reason) — "auditable after the fact" was
previously just a docstring claim with nothing persisted past the
process's own environment. Logged only when the guard actually ENGAGES
(a dev-checkout process); an installed `nx` never pays for a log line
the guard never needed to consult.

Because many T2 domain stores (and the catalog client, and T1's
`HttpScratchStore`) send a READ over POST when the query does not fit a
GET query string (search/lookup bodies, batch resolves,
`HttpCatalogClient.traverse`, `operator-query`, `answer_plan_search`,
`HttpScratchStore.search`/`list_entries`/`flagged_entries`/
`resolve_prefix_candidates` — the last one is the MCP `scratch` tool's
`get`/`delete` disambiguation fallback on an ambiguous or missing id, a
pure lookup that was misclassified as a write for one review round and
turned an ordinary "not found" UX into an uncaught guard error from a
dev checkout), each bespoke/mixin `_post` carries a `mutates: bool =
True` kwarg — the safe default, since most `_post` call sites really are
writes. The identified read-shaped POST call sites pass `mutates=False`
to exempt themselves from the guard; `_get` and `_delete` need no such
parameter (GET is always a read, and no DELETE endpoint in this codebase
is a query). T3's `_post` is a single funnel for both reads and writes
for a different reason (there is no `_get`/`_post` split at all —
everything goes over POST), so it keys on the endpoint PATH's suffix
instead (`_T3_WRITE_PATH_SUFFIXES`) rather than a per-call flag.

**Residual, closed.** `HttpTelemetryStore.record_routing_event` used to bypass
the guarded transport with a raw `self._client.request(...)` call (nexus-gjv9b).
It now goes through `_post` with the default `mutates=True`, like every other
T2 write, so an unopted-in dev checkout is refused before any network
attempt.

### Concurrency Model ([RDR-063](rdr/rdr-063-t2-domain-split.md) Phase 2) — HISTORICAL

> **This subsection describes the retired SQLite substrate.** The per-store
> `sqlite3.Connection`s, WAL locks, and `busy_timeout` tuning below were
> deleted with the SQLite stores (RDR-158 P4, nexus-i711w); concurrency is
> now arbitered by the engine's Postgres. Kept as design heritage for the
> domain-split shape the HTTP twins inherited.

Phase 2 replaced a single shared connection with per-store connections:

| Phase      | Connection                | Lock                          | Cross-domain writes     |
|------------|---------------------------|-------------------------------|-------------------------|
| Phase 1    | one `SharedConnection`    | one `threading.Lock`          | serialized in Python    |
| Phase 2    | one per store             | one `threading.Lock` per store | coordinated in SQLite   |

Phase 2 consequences:

- **Cross-domain reads no longer block on unrelated writes**: a
  `memory_search` on one thread and a `answer_plan_save` on another run in
  parallel because the Phase 1 shared Python mutex is gone. Concurrent
  *writes* across domains still serialize at SQLite's single-writer
  WAL lock. The serving `busy_timeout` is 30000 ([RDR-129](rdr/rdr-129-t2-daemon-serving-path-cross-store-contention.md) B1; the
  earlier 5000 was falsified under sustained multi-writer load) and the
  daemon dispatch retries on a transient `database is locked` ([RDR-129](rdr/rdr-129-t2-daemon-serving-path-cross-store-contention.md)
  B2), so a contention window past the timeout becomes a wait, not a
  dropped best-effort write.
- **Telemetry no longer interferes with search**: MCP relevance-log
  writes run on the telemetry connection, so `memory_search` is not
  blocked by access-tracking hooks.
- **Cluster rebuilds don't freeze memory**: `HttpTaxonomyStore.discover_topics`
  runs on the taxonomy connection. The long numpy clustering phase holds
  no T2 locks, so interactive memory operations continue during the
  bulk of the rebuild. (The initial embedding-fetch snapshot still briefly
  acquires the taxonomy connection's lock, as any read does.)
- **Parallel writes to the same store are serialized** by that store's
  own `threading.Lock` plus the SQLite file-level write lock -- callers
  never see `OperationalError: database is locked`.

### Cross-process single writer ([RDR-120](rdr/rdr-120-storage-substrate-split.md) / [RDR-128](rdr/rdr-128-t2-single-writer-enforcement.md)) — HISTORICAL

> **This whole section describes a retired mechanism.** The T2 daemon, its
> client, and the `nx daemon t2` verb group were deleted by nexus-i711w
> (RDR-158 P4). The problem it solved — many processes contending on one
> SQLite WAL writer lock — does not exist against Postgres, which is the write
> arbiter now. The section is kept because the RDR-129/140/146 sequence is the
> design heritage behind the current single-writer *lease* primitive
> (`daemon/service_registry.py`), which generalised out of it; read it as how
> we got here, not as how T2 works today.

The per-store `busy_timeout` above absorbs *within-process* cross-domain
contention. *Across* processes, `memory.db` had a single owner: the **T2
daemon** ([RDR-120](rdr/rdr-120-storage-substrate-split.md)). Other processes reached T2 through it over a local RPC
(`nexus.daemon.t2_client.T2Client`) rather than opening the WAL writer
lock directly.

[RDR-128](rdr/rdr-128-t2-single-writer-enforcement.md) enforces that invariant after it had drifted (20+ direct openers
contended on the one WAL writer lock and produced a string of `database
is locked` daemon incidents):

- **Routing.** `mcp_infra.t2_index_write(write_fn)` runs a write through
  the daemon when reachable (decided by an up-front `database.hello()`
  probe), else a direct `T2Database` fallback. The hot/automated writers
  route through it: the indexer (chash + taxonomy persist + aspect
  enqueue), the SessionEnd flush, and the routable CLI writers. (The
  `aspect_worker` poll went with the aspect queue table, nexus-hbnml: the
  worker claims `aspects` tuples from the engine directly.) The daemon RPC
  wire protocol decodes dataclasses to plain dicts, so methods
  taking/returning a dataclass the caller introspects
  (`document_aspects.upsert`) either stay direct or reconstruct on the
  client side.
- **Enforcement.** `nexus.storage_boundary_lint` (wired into `nx doctor
  --check-storage-boundary`) hard-fails any raw `sqlite3.connect` or
  direct `T2Database(...)` construction outside its explicit named
  allowlists. The per-line `epsilon-allow` escape token was RETIRED at
  RDR-186 P4 (census-to-zero): surviving sites — NO `sqlite3.connect`
  at all (`SQLITE_CONNECT_ALLOWLIST` is empty since 2026-08-29: the two
  frozen-source diagnostics went with their downgrade rationale, because
  there is no path back to the Chroma/SQLite era) and
  the documented-irreducible direct constructions
  (`T2DATABASE_CONSTRUCTION_ALLOWLIST`) — are enumerated per file with
  exact counts in `storage_boundary_lint.py`; a new site is a hard
  failure, never a comment to write.
- **Bootstrap serialization.** `nx upgrade` and the daemon's own startup
  migration take an exclusive `fcntl.flock` on
  `~/.config/nexus/t2_migration.lock` before any schema write, and the
  startup migration is lock-tolerant (`busy_timeout=30000` + bounded
  retry) so a transient foreign lock waits rather than crashes.
- **Exactly-one-daemon enforcement ([RDR-129](rdr/rdr-129-t2-daemon-serving-path-cross-store-contention.md)).** [RDR-128](rdr/rdr-128-t2-single-writer-enforcement.md) routed writers
  through the daemon; [RDR-129](rdr/rdr-129-t2-daemon-serving-path-cross-store-contention.md) hardens the guarantee that there is only
  *one* daemon per `memory.db`. On startup the daemon sweeps every live
  t2 daemon holding the data file open (open-fd probe: `/proc/<pid>/fd`
  on Linux, `lsof` on macOS) and reaps each non-self one, not just the
  addr-file pid (A1). `stop()` no longer releases the spawn lock early;
  the OS drops it on process exit, and `ensure-running` waits on the
  predecessor's PID liveness (not the discovery file) before respawning,
  so a version cycle converges to exactly one daemon, never zero (A2).
  `nx doctor` reports a daemon-multiplicity census as a hard error (A3)
  and surfaces a dropped-best-effort-write meter as a soft warning (B4);
  the drop log path is `~/.config/nexus/dropped_writes.jsonl`
  (`NX_DROPPED_WRITES_LOG_PATH` override).
- **Supervisor & ownership model ([RDR-140](rdr/rdr-140-t2-daemon-supervisor-ownership-model.md)).** Where [RDR-129](rdr/rdr-129-t2-daemon-serving-path-cross-store-contention.md) made the
  reap unconditional, [RDR-140](rdr/rdr-140-t2-daemon-supervisor-ownership-model.md) makes the *election* single-flight and the
  *reap* ownership-aware, ending the spawn-race / lock-thrash churn under
  many concurrent stacks. `ensure-running` takes a blocking
  coordination flock around the discover→spawn decision and re-discovers
  after acquiring it, so K racing stacks converge to exactly one cold
  spawn with the rest attaching (no thundering herd). A spawn-lock loser
  quiet-attaches (exit 0, never opens `T2Database`) instead of crashing.
  The startup reap spares a healthy, current-version peer named in the
  addr token (wait-then-force: let a mid-shutdown peer drain, force only
  if it overstays — never coexist) while still reaping stale-version and
  unreachable/orphaned writers, so the single-writer backstop is
  preserved. A bounded crash-loop guard (sentinel `t2_crashloop.json`)
  stops `ensure-running` respawns after N failures in a window and
  surfaces a `restarts_in_window` count in `nx daemon t2 status`. The
  non-daemon direct-writer fallbacks (the `t2_index_write`
  schema-mismatch arm) remain the [RDR-128](rdr/rdr-128-t2-single-writer-enforcement.md) A1 boundary, unchanged.
- **Catalog behind the daemon ([RDR-146](rdr/rdr-146-catalog-store-behind-daemon.md)) — HISTORICAL.** `.catalog.db` (the 8th T2
  domain store, on its own file) was the last shared-state store still on
  the direct-`sqlite3` model; GH #1046 was its starvation symptom (an
  interactive `nx dt index` starved ~30 min by a hook-spawned `nx index
  repo` on the shared catalog writer). RDR-146 put the one rich local
  `Catalog` behind the T2 daemon with a write-only op whitelist. The
  daemon died in nexus-i711w sub-stage B and the local catalog itself in
  the terminal i711w deletion; what SURVIVES of RDR-146 is its typed
  factory surface — consumers reach the (now service-backed)
  catalog through `make_catalog_reader` / `make_catalog_writer`
  (`HttpCatalogClient` under both), still enforced by
  the same boundary lint (`CATALOG_CONSTRUCTION_BASELINE = 0`). The
  daemon-era fairness protocol (an interactive-write window the background
  indexer polled and yielded to, tagged by `NX_WRITE_PRIORITY`) is deleted
  (nexus-yp99m): the service writer never reported a pending interactive
  write, so it never yielded. `nx index repo --on-locked` now governs only the
  per-repo advisory lock.

**Migration Registry — DELETED** ([RDR-076](rdr/rdr-076-idempotent-upgrade-mechanism.md) → RDR-158 P4 Stage 4, nexus-i711w):
the client-side T2 migration chain (`src/nexus/db/migrations.py`: the
`MIGRATIONS` / `T3_UPGRADES` registries, `apply_pending`,
`T2Database.bootstrap_schema`, the migration flock) is deleted. Schema is
engine-owned via Liquibase in every mode; any local `.db` file left over
from the pre-PG era is a relic that nothing reads, migrates, re-stamps, or
probes ([RDR-176](rdr/rdr-176-survivable-managed-migration-readiness.md) Gap 2's
downgrade rationale was retired 2026-08-29 — there is no path back). `T2Database.__init__()` constructs the
domain stores (all HTTP clients) and runs no schema work; its
`run_migrations` parameter is retained-and-ignored for signature stability.
Installs still carrying pre-PG local data use the pinned last
migration-capable 6.x release (the two-hop redirect).

**Auto-upgrade**: `nx upgrade --auto` runs as the second SessionStart hook (after
`nx_setup_notice.py`, which only prints the setup notice),
converging pending ladder rungs and preconditions silently (there are no
local T2 migrations — RDR-158 P4 Stage 4).

See `src/nexus/db/t2/__init__.py` for the facade source and
`tests/test_t2_concurrency.py` for the concurrency test suite.

## Storage-Service Supervisor: Migration-Aware Readiness (nexus-8vp0i)

`daemon/storage_service_daemon.py`'s `_wait_for_service_ready` used a flat
60s timeout for the engine's `GET /health` to turn 200. The engine runs
Liquibase BEFORE binding HTTP, so `/health` is unreachable for the entire
migration — a real first-boot migration on a large store runs 20-25 minutes
(rdr180-001 on 107k chunks) — and the old timeout killed the engine
mid-changeset, leaving `databasechangeloglock` stuck `locked=true`
(Liquibase's lock row has no session binding to clear it) and looping under
launchd `KeepAlive`. `daemon/readiness.py`'s `ReadinessMonitor` (a pure state
machine — clock/log-reader/pg-probe/health-probe/process-poll all injected,
no I/O of its own) fixes the "wait vs kill" decision: a phase's deadline
resets on any progress (a new log line, an admin backend `state='active'` in
`pg_stat_activity`, or a `/health` answer), 60s outside a migration, 600s of
silence inside one, widening to 3600s when Postgres can't be probed. The
supervisor releases a stale `databasechangeloglock` before every spawn and
after killing a stalled or crashed engine, but ONLY once a liveness gate
clears — no live engine process for this `config_dir` (process-table scan)
AND no admin backend actively `EXECUTING` — since a killed supervisor's
engine can survive it (no `PR_SET_PDEATHSIG` off Linux), and terminating a
still-migrating engine's connections would be worse than the stuck lock it
is meant to fix. A "Waiting for changelog lock" log line alone never
triggers this cleanup (Liquibase gives up on its own after its own 10-minute
wait and exits, which is what actually triggers it); the terminated pids are
logged, not discarded.

## Collection Identity (RDR-229)

Design of record: [RDR-229](rdr/rdr-229-collection-name-becomes-a-label.md). A collection is a row of `nexus.catalog_collections`, the per-tenant registry. Since RDR-229 the **identity of that row is `collection_id`** (a `bigint` identity column, unique across the installation, with `UNIQUE (tenant_id, collection_id)` as the target every reference uses). **The name is a label**: a display string that the registry keeps unique among live rows and that a rename may change. Everything the old conformant name (`<content_type>__<owner_id>__<embedding_model>__v<n>`, RDR-103) used to carry sits in columns of the same row: `content_type`, `owner_id`, `embedding_model`, `model_version`, `dimension`, `lifecycle_state`. Code reads those columns. The name is parsed in a few named places: to register a name the user typed, to import a name from another install, and to report a name that disagrees with its row (`legacy_names`, the parser the rest of the client goes through), and in `sensitive_write.py`, which reads the embedder token of a conformant name first and asks the registry row only for a label of the minted form and for a collection's bge sibling.

Nothing was renamed by the rollout: an existing collection's name became its label unchanged. The shipped phases are 1 to 3; Phase 4 (P4.1, dropping the name columns and keys) has not shipped, so the name columns still exist and several rules below hold "until P4.1".

**Callers.** Every engine route that takes a collection accepts a `collection_id` or a label. A label is resolved to the id once, at the route boundary, by `CollectionRegistry` (keyed by id with a label index beside it), and responses carry both. A request that names an id that no row has is 404 `unknown_collection_id`; the id of a retired row (a rename's or a supersede's tombstone) is 409 `collection_superseded`; a label with no row is the 422 `unregistered_collection`. A write to a collection with no registry row is refused, never stubbed (RDR-204). `nx collection list` shows the id beside the label and attributes, and `nx collection delete` takes a label or `--id N` (RDR-229 P3.12; the engine's delete route takes a label or a `collection_id`, and answers 409 `collection_label_ambiguous` for a label that more than one live row holds). The client refuses a delete by a retired label whose named successor is live, and a retired id is the engine's 409 `collection_superseded`; a retired label with no live successor is deleted.

**Labels and the mint.** A collection registered by attributes alone (a new `knowledge` subject, via the `(content_type, owner_id, embedding_model, model_version)` tuple) gets an engine-minted label, `c<id>`, with no prefix. A registration finds the live row of the tuple first and mints only when there is none; a partial UNIQUE index on the tuple makes two racing first mints one row. `docs__` and `code__` collections of a repo are registered by `nx index repo` under the rendered conformant label. The label rule, checked wherever a user's label enters (registration, rename target, re-embed target): non-empty, valid UTF-8, no control character, at most 255 bytes, no `/`, no `,`, no leading or trailing whitespace, and not of the minted form (`c` and digits), which the engine reserves. An import checks the shape clauses only, because it carries another install's labels, so the minted-form clause does not apply to an imported label. A label a one-row rename has moved a collection **away from** stays reserved until P4.1, because name-keyed tables still carry rows under it: a registration, supersede successor, rename target or per-collection import that would make it live is the 409 `label_reserved`, and the mint treats it as taken and draws the next id. A whole-tenant restore loads only an empty tenant and is exempt.

**The stamp (strangler order).** The id reached the referencing tables by expand, switch, contract. Expand: every table that named a collection gained a nullable `collection_id` beside its name column, and the engine writes both on every insert. The old rows are filled by registered **data moves** ([RDR-246](rdr/rdr-246-data-moves-are-background-jobs.md), below): one `rdr229-stamp-<table>` move per table, so no Liquibase changeset rewrites a growing table inside the boot-time schema walk. A CHECK per table (added `NOT VALID`) says a row with a name has an id, and is validated by the move's `on_complete`. A row whose name has no registry row in its tenant (an orphan) cannot be stamped: it leaves the CHECK `NOT VALID` and the label incomplete, the row is write-frozen, and `nx doctor` names the table; the operator registers or deletes the orphans and then runs `SELECT nexus.rdr229_restamp('<table>')`. Switch: each foreign key gets an id twin (`NOT VALID`, validated by its own move), the chunk tables get id keys per leaf and the RDR-225 composite on the id (swap moves), and the engine's per-collection indexes are rebuilt `WHERE collection_id = <id>` under a name hashed from model, tenant and id, so a rename never strands one. The history tables (`relevance_log`, `search_telemetry`, `hook_failures`, `gc_audit`) get a nullable id for joins and keep the label as written: a rename stops rewriting them.

**The completion check: gates 1 to 3 and the latch.** After the schema walk, and again whenever the move worker records a `completed_at`, the engine runs `CompletionCheck` (read only, admin connection). It decides, per install, when readers may leave the name path:

1. every stamp move and every id-twin validation move has completed (and the twin keys are present and validated): the engine's per-collection index pass may start, and so may the per-leaf id unique-index pass that registers the swap moves;
2. also both swap moves, the three child validation moves and the quarantine-origin backfill: the id-predicate index builds may start;
3. also every collection the planner would index has a VALID id-predicate index, read from the registry and the index catalog (never from the absence of name indexes).

Each gate also refuses while the `catalog_collections_superseded_by_id_check` CHECK is missing. **The latch:** the first time gate 3 holds, the engine writes a row in `nexus.rdr229_gate_latch`; from then on the engine's readers (the id-keyed repositories, `CollectionRegistry`, the SQL readers) go by the latch, so a live gate 3 that dips later (an id index rebuilding) does not move them back. The check reports in its own `GET /v1/status` field, `rdr229_completion` (the three gates, labels still incomplete, CHECKs missing, tables whose VALIDATE waits, each with operator text), never in `boot_work`: the gates wait by design, and a `boot_work` entry would read as work in progress to `nx upgrade`. The field carries no tenant number; the counts behind `nx doctor`'s RDR-229 rows come from the tenant-scoped `GET /v1/catalog/rdr229_completion_counts`. An absent field means "not known yet", never "every gate holds". On an install whose PostgreSQL cannot run the moves (a BYO or `--no-pg-bundle` cluster without the `pg_background` extension), the moves over tables that are not empty report `blocked:`, no gate holds, the readers stay on names and the rename keeps its old path; a move over an empty table is finished by the worker itself with no run (a fresh install lifts the boot floor without the extension), and the boot floor, which stays closed on a store with rows, names `pg_background` in its `missing` list.

**Rename has two regimes.** Before the latch, a rename is the name path: it rewrites the fourteen name-scoped tables and gives the collection a new registry row and a new id. After it, a rename is **one row**: it updates the registry row's `name`, and its content type and owner from the new name, bar one exception (the client names them from the new name; [collections.md](collections.md) Rule 3 has the exception), and the id is stable, so none of the fourteen name-scoped tables is rewritten and the per-collection indexes stay. It still re-points what names the label outside those tables: tombstones' `superseded_by`, the `nx-note://` source URIs of the collection's documents, aspects and highlights, the queued aspect task bodies, and the quarantine origin tags. That is only safe once the seven registry name keys that would refuse the UPDATE (`chunks_collection_fk`, `canary_query_ring_collection_fk`, and the `document_aspects`, `topics`, `taxonomy_meta`, `document_highlights` and `topic_assignments` keys) are gone. The engine registers one more data move at gate 3, the **name-key drop move** (`NameKeyDropMove`), to drop them. It also drops an eighth key, `aspect_extraction_queue`'s, where that table still exists, but only because P4.1's primary-key swap cannot drop `(tenant_id, name)` under it: that key refuses no rename. Between the latch and the moment the one-row rename can run, the engine refuses a rename with 409 `rename_refused`, and `missing` names what is outstanding: `name_key_drop_move` (not complete), `restart` (a listed P3.5b changeset failed to apply on its own; the restart that latches gate 3 normally applies them; one skipped under lock contention, `vectors-078-4`, leaves `restart`), `latch_row_missing`, `p35b_list_missing`, `readiness_unreadable` or `p35c_readers_absent`. The per-store `rename_collection` routes (chash, taxonomy, telemetry, aspects, highlights) are no-ops in the one-row regime; they answer 409 `rename_not_in_registry` when the registry did not move first, and the engine answers `rename_path_mismatch` when asked for a one-row rename it cannot run. A rename or supersede that cannot lock its registry row within 10 s is 503 `rename_busy`.

**The restart.** A few changesets (P3.5b's SQL readers on tables outside the chunk family) are CONTINUE changesets that apply at the first boot after their move completes. When every stamp move is complete and one of them has not applied, `GET /v1/status` `boot_work` carries an `rdr229-restart` entry; the restart applies them, and on a fresh or half-stamped store it is also what lets gate 3 latch. `rdr229_completion.rename_missing` reads `restart` only when a listed changeset fails to apply on its own; the one-row rename waits for them. The client's `engine_busy_reason` (`daemon/pg_bundle_refresh.py`) and `boot_work_settled` (`scripts/upgrade_boot_writes.py`) exclude that entry, so `nx upgrade`'s bundle swap, which is the restart, is not deferred by the condition it would resolve. Moves that are still running count as work and do defer it.

**Compatibility.** Past the point where P3.7 ships, the referencing tables' name columns are no longer maintained for a renamed collection, so an engine downgraded past it reads stale names; no engine older than `engine-service-v0.1.209` is a valid downgrade target on the current schema (it dropped the legacy name columns), and the practical rollback is a restore from a pre-upgrade backup (the rollback runbook for the P3.1 down-step is [`runbooks/rdr-229-p31-rollback.md`](runbooks/rdr-229-p31-rollback.md)). A client that predates a typed reason reads its 409 as a failed call and shows the engine's message; nothing is moved or lost. The recovery bundle carries each collection's registry row from format 3 ([catalog.md](catalog.md)); a bundle from before that imports through the name path for the releases RDR-229 sets.

## Data Moves (RDR-246)

A Liquibase changeset may change schema; it may not move rows whose count grows with user data, because the changeset walk runs before the engine binds HTTP and a long rewrite would hold the engine down ([RDR-246](rdr/rdr-246-data-moves-are-background-jobs.md)). A *data move* is the replacement: one row in the engine's `nexus.data_moves` registry, registered by a changeset, which the engine works as a background job after it serves. The pieces:

- **`DataMoveWorker`** (`service/src/main/java/dev/nexus/service/datamove/`) is the engine thread that works open moves, oldest first, one at a time. For each tenant (and, for `nexus.chunks`, each leaf partition) it CALLs dml_utils' `run_migration_chunks` procedure (the committing procedure `run_migration_chunks_committing` of a library older than v1.26.0, whichever is installed) with `i_max_retries => 0` on a dedicated connection, so each chunk commits on its own and a stop resumes from the last committed batch. A failed move is not retried; a blocked one is, with backoff. `NX_DATA_MOVE_SLEEP_MS` overrides every move's `sleep_ms`, and on a local engine `NX_DATA_MOVE_THREADS` (1 to 4, 3 from the supervisor) is the worker count a CALL runs the chunks of the vetted stamp moves on, one for every other move and on a managed engine; see [configuration](configuration.md).
- **The dml_utils and ddl_utils install.** `DmlUtilsInstaller` applies the two vendored libraries' changelogs (under `service/src/main/resources/db/vendor`, revisions pinned in `pins.properties`) at boot, as `dml_utils_owner`, before the nexus changelog; it never fails a boot over them. The cluster-superuser half, which `nexus_admin` cannot do, is `db/pg_bootstrap/dml_utils.py` (`bootstrap_dml_utils`, called from `db/pg_provision.py`): the `pg_background` extension, the three NOLOGIN library roles and the `liquibase` schema. Best-effort: a bundle without `pg_background` changes nothing and registered moves read `blocked:`. A re-pin that edits changesets an install already applied is recorded in `db/vendor/baseline-breaks.properties` (`scripts/vendor_dml_utils.py --baseline-break`); an install of that old baseline is retired by rename (`LibraryRetirement`): its schemas and tracking tables take a `_retired_<old pin>` suffix, no row changes, and the new pin installs fresh. A live move defers that to the next boot (`State.DEFERRED`), and the old library serves the move meanwhile: a live move is an unfinished run (of a move that is not superseded; a failed move's run holds it, since an operator can re-arm the move), an open move with an unarchived run, or a connected `nexus-data-move-*` backend. The rename's transaction locks the run table and looks again, so a worker that starts a run after the first look waits behind the lock, and one already running holds a `nexus-data-move-*` backend that the second look sees. The schema rename itself does not wait for a CALL that is already running (measured), so the lock, not the rename, is what holds a starting worker. Three gaps stay: a worker of another engine process that does not name its backends `nexus-data-move-*` is invisible to the second look, and one that connects after the commit and before this boot's walk finishes finds no `dml_utils` (so a rolling restart, an older engine running moves while a newer one boots, is not covered, only the single engine this process is); `pg_stat_activity` shows another role's `application_name` only to a role that may see it; and a move registered after the second look opens no run until a worker starts it, and the worker that starts it takes the lock. An install whose tracking table holds a changeset that no recorded break dropped or edited (the shape of a rollback from a newer library) is refused, not retired, and nothing is renamed. The engine never drops the retired schemas: they stay until an operator drops them, and `nx doctor` lists them with the DROP (`LibraryUpgradeBootWork`, the `data-move-library-upgrade` and `data-move-library-retired` boot_work entries). A deferral shows in the same place.
- **`boot_work` entries.** `MoveBootWork` publishes each open or failed move in `GET /v1/status` as a `boot_work` entry with id `data-move:<label>` (the state is the text of `what` up to its first colon), and `data-move-worker` or `data-move-boot-work` when the worker or its reporter is not running. `NX_DATA_MOVE_STALL_MINUTES` sets when a silent CALL reads `stalled:`.
- **`nx doctor`.** `data_moves_health.py` turns those entries into the `Data move <label>`, `Data move worker`, `Data move reporting` and `Data moves` rows ([cli-reference](cli-reference.md#nx-doctor)). RDR-229's collection-id stamp, validation, swap and name-key drop moves are the largest user of the registry ([Collection Identity](#collection-identity-rdr-229)); they publish their completion in `rdr229_completion`, not `boot_work`. The state table and the operator statements are in [engine-service-release](agents/engine-service-release.md#data-moves-a-changeset-changes-schema-a-move-moves-rows-rdr-246).

## Module Map

| Area | Files | What they do |
|------|-------|-------------|
| **Entry** | `cli.py`, `commands/` | Click CLI, one file per command group |
| **Command preambles** | `commands/rdr.py` (`preamble` subgroup), `commands/command_context.py`, `commands/continuation_context.py` (the `continuation` preamble, with its time budget), `conexus/commands/*.md` | [RDR-130](rdr/rdr-130-command-preambles-via-nx-cli.md): slash-command context preambles. Each of the 18 conexus slash commands injects its preamble via a single-line `` !`nx <subcommand> -- "$ARGUMENTS"` `` call — 5 RDR-lifecycle commands use `nx rdr preamble <name>`, 12 agent-relay commands use `nx command-context <name>`, and `setup.md` is exempt. Preamble logic lives in the tested `nx` CLI (normal Python, unit-covered) and prints markdown; Claude Code injects that stdout as plain text and does NOT re-parse it, so emitted tables/fences are safe. No command inlines bash, no command depends on `$CLAUDE_PLUGIN_ROOT` (empty in command-bash context); a static guard (`test_every_command_uses_single_line_nx`) enforces the single-line form across every command but the exempt `setup`. Replaced the inlined-bash approach whose fenced-block truncation caused the 5.1.2 regression class |
| **Catalog** | `catalog/http_catalog_client.py`, `catalog/catalog_protocol.py`, `catalog/factory.py`, `catalog/types.py`, `catalog/tumbler.py`, `catalog/link_generator.py`, `catalog/auto_linker.py`, `catalog/store_hook.py`, `catalog/collection_name.py`, `catalog/dchash/`, `commands/catalog_cmds/span.py` | Service-owned document registry + typed link graph (the engine's Postgres tables, reached through `HttpCatalogClient` via the `make_catalog_reader`/`make_catalog_writer` factories — the local JSONL+SQLite catalog was deleted in the nexus-i711w terminal deletion, RDR-158 P4). Tumbler addressing, `descendants()`/`ancestors()`/`lca()` hierarchy helpers, `resolve_chunk()` ghost element resolution, idempotent link upsert, composable query, bulk ops, audit. Auto-linker creates links from T1 link-context on every `store_put`. `store_hook.py` is the shared `store_put`-origin primitive: `catalog_store_hook`/`catalog_store_hook_tracked` register the catalog row at write time, and `resolve_knowledge_doc_for_chash` (nexus-5axey) is the chash-keyed dedup/delete/reap lookup — `content_type == "knowledge"` with no `file_path`, unambiguous match only, ambiguous candidates deliberately left for `nx catalog gc` rather than guessed. `reap_catalog_manifest_for_chashes` (nexus-o8dil.5, RDR-191 F10c) is the shared tombstone-before-delete primitive both `commands/store.py` (`nx store delete`) and `db/http_vector_client.py` (`expire()`) call: ordering is load-bearing, it MUST run BEFORE the T3 chunk delete, never after, because the engine's delete is anti-join-scoped and refuses to remove a chunk any live manifest row still references, including the very document's own not-yet-tombstoned row (see [Delete anti-join](#delete-anti-join) below). `collection_name.py` validates conformant collection-name shape (`<content_type>__<owner_id>__<embedding_model>__v<n>`, RDR-103) at construction time. `dchash/` ([RDR-171](rdr/rdr-171-finegrain-content-stable-spans.md)) is the `dchash:<hash>:<start>-<end>` span: `text.py` defines the canonical text and the span grammar, `mint.py` makes a span from a passage or offsets, `source.py` reads the source file and reports a span's status, and `link_audit.py` is the link-graph audit moved out of the client. `commands/catalog_cmds/span.py` is `nx catalog span`, which prints one |
| **Storage** | `db/t1.py`, `db/t2/`, `db/t3.py`, `db/http_vector_client.py`, `db/managed_endpoint.py`, `db/service_endpoint.py`, `db/pg_provision.py`, `db/limits.py`, `db/engine_reasons.py`, `db/local_ef.py`, `db/inmemory_vector_store.py`, `db/minilm_direct.py`, `db/pg_upgrade/` (the local PostgreSQL 17 to 19 job), `db/pg_managed_conf/` | Tier implementations. T2 is a package split into domain stores (see § T2 Domain Stores). `make_t3()` (`db/__init__.py`) returns `HttpVectorClient` (T3 over the nexus-service `/v1/vectors`) by default; `db/t3.py` is the retired serving path, now chroma-free and kept only as the test facade + ETL wrapper (RDR-155 P4b P3). `managed_endpoint.py` / `service_endpoint.py` resolve the service URL/token (T3 reads `NX_SERVICE_URL`; the T2-stores/catalog resolver uses `NX_SERVICE_HOST`/`PORT`); `pg_provision.py` provisions the local PG17 cluster + writes `pg_credentials`. `limits.py` is the single source of truth for size/batch/concurrency ceilings (`chroma_quotas.py` was DELETED at RDR-155 P4b P3; its `QuotaValidator` died with no replacement). `engine_reasons.py` is the client's one copy of the engine's typed-error `reason` vocabulary (nexus-bgvnx; Design Decisions 7). `inmemory_vector_store.py` is the dependency-free in-process substrate the tests and the plan session cache (`mcp/plan_cache_registry.py`) use; `minilm_direct.py` is the nexus-owned embedding function that replaced chromadb's (`voyage_ef.py` was DELETED at nexus-sghyo — the client does no Voyage embedding; the engine embeds server-side). `local_ef.py` provides the local ONNX embedding function |
| **Service stack** | `daemon/storage_service_daemon.py`, `daemon/aspect_worker_daemon.py`, `daemon/binary_install.py`, `daemon/stop_outcome.py`, `commands/uninstall.py`, `db/storage_mode.py` | Native nexus-service lifecycle ([RDR-155](rdr/rdr-155-pgvector-t3-consolidation.md)/161): `storage_service_daemon.py` supervises the PostgreSQL 19 + pgvector + service binary on a fresh install (a cluster created on 17 stays on 17 until `nx daemon service pg-upgrade --apply`); `binary_install.py` fetches/installs the engine-service binary (`PINNED_SERVICE_TAG` — DERIVED from `REQUIRED_ENGINE_VERSION` in `engine_version.py`, never an independent literal — the single engine identity per release; `None` pre-6.0). `aspect_worker_daemon.py` (`nx daemon aspect-worker start`, [RDR-173](rdr/rdr-173-service-mode-aspect-worker-hosting.md)) is a leased, per-tenant host for the aspect-extraction loop + `reclaim_stale`, one more tier on the [RDR-149](rdr/rdr-149-unified-service-registry-substrate.md) service-registry substrate — spawned automatically (spawn-if-absent, single-flight) by the `store_put` enqueue hook so extraction no longer depends on the storing process's lifetime. `commands/guided_upgrade_cmd.py` (`nx guided-upgrade`) and `commands/migrate_cmd.py` (`nx migrate-to-service`) were the [RDR-159](rdr/rdr-159-guided-upgrade-migration.md) provision-then-ETL pair (cross-model mode [RDR-162](rdr/rdr-162-truthful-post-rdr160-upgrade-path.md)); [RDR-185](rdr/rdr-185-single-ladder-convergent-upgrade.md) folded their ETL/verify/report engine into a substrate rung of the ladder `nx upgrade` walks (see **Upgrade ladder** below), and RDR-155 P4b then **deleted both files and that rung** along with the rest of the Chroma read path — they are not present in this release. A pre-PG install is migrated by the pinned last migration-capable release (`nx guided-upgrade` there), not by anything in this tree, and nothing here detects one; the true demoted-not-deleted survivor is `nx hooks update-all` (`nx collection backfill-hash` was deleted by the RDR-223 P3 follow-ups: the chunk id is the chash, and its `col.upsert` has no counterpart on the service handle) (see [cli-reference.md § Internal upgrade primitives](cli-reference.md#internal-upgrade-primitives)). `uninstall.py` (`nx uninstall`, [RDR-165](rdr/rdr-165-agent-lifecycle-and-operations.md)) is the first-class teardown for both local-service and managed-only installs. `stop_outcome.py` holds `StopOutcome`, the result of `stop_storage_service` (the pids signalled, the survivors, and the pids it identified but could not signal, `unsignalled`, which make `nx daemon service stop` exit 1 before PostgreSQL); `storage_service_daemon.py` re-exports it. `storage_mode.py` routes each T2/T1 store to the service backend, the only backend since RDR-158 — `NX_STORAGE_BACKEND=sqlite` hard-errors with a pointer to the pre-Postgres runbook rather than selecting anything ([RDR-152](rdr/rdr-152-postgres-java-storage-service.md)) |
| **Upgrade ladder** | `upgrade_ladder/protocol.py`, `upgrade_ladder/registry.py`, `upgrade_ladder/completion.py`, `upgrade_ladder/runner.py`, `upgrade_ladder/preconditions.py`, `upgrade_ladder/census_progress.py`, `upgrade_ladder/rungs/` (including `rungs/rdr192_memo.py`), `commands/upgrade.py` | [RDR-185](rdr/rdr-185-single-ladder-convergent-upgrade.md): every DATA transition is a rung on ONE ordered ladder, auto-applied when newer code meets older data — extending the proven T2 `apply_pending` model to all axes. `registry.py` holds the walk order with RQ2's hard edges validated as data; it holds five rungs, in walk order: `rdr192-manifest-backfill`, `note-tags-array`, `manifest-section-labels`, `manifest-span-fill` and `retire-keys-sweep` (RDR-155 P4b removed the t2-schema and substrate rungs with the Chroma and client-SQLite machinery). Section labels and the span fill wait on the backfill, and the sweep waits on all four. `rungs/rdr192_memo.py` holds the backfill rung's residual memo, a per-tenant T2 note of the last failed attempt. On a local engine `nx upgrade --auto` runs the sweep too, an unattended write that defers while a precondition stands. `runner.py` walks it under the [RDR-142](rdr/rdr-142-migration-completeness-vs-version-row.md) verify-before-record guard; `completion.py` is the ladder-local completion store from which the position is DERIVED (max contiguous verified prefix — never stored, no setter). `preconditions.py` converges the non-data axes (package, engine, process, provisioning) STATELESSLY before the walk: re-derived from on-disk state every invocation (provenance sidecar, lease, package metadata), never recorded — crash-loop-safe by construction. `census_progress.py` keeps the RDR-192 rung's census readings across `nx upgrade --auto` sessions (one T2 memory note per tenant), so a time-limited session resumes the census where the last one stopped. `commands/upgrade.py` (`nx upgrade`) is the single trigger; `nx doctor` reports pending rungs read-only |
| **Indexing** | `indexer.py`, `code_indexer.py`, `prose_indexer.py`, `index_context.py`, `indexer_utils.py`, `classifier.py`, `chunker.py`, `md_chunker.py`, `doc_indexer.py`, `pdf_extractor.py`, `pdf_chunker.py`, `bib_enricher.py`, `languages.py`, `pipeline_stages.py`, `checkpoint.py` | Repo indexing pipeline (decomposed per [RDR-032](rdr/rdr-032-indexer-decomposition.md)). `bib_enricher.py` queries Semantic Scholar for bibliographic metadata; `pdf_extractor.py` sends every PDF to MinerU for layout and LaTeX extraction; a page whose MinerU attempt fails is retried without formulas, then read from its PDF text layer through PyMuPDF, then marked unextracted (RDR-237), so one bad page no longer aborts the document. MinerU, torch, torchvision and pdftext are the on-demand `pdf` extra since nexus-2k66t.4.2 (a default dependency from nexus-2fyb until then): `pdf_stack.py` reports present, absent or broken without importing torch, and every PDF entry point (`nx index pdf`, `nx dt index` and `nx dt capture`, `nx mineru start`, `nx collection reindex`, `nx index repo`) calls `pdf_stack.ensure_or_exit` before anything is written, which installs the stack into a new generation and re-runs the command there, or stops with exit 69 (refused, with the command to run), 75 (network) or 70 (installer). The library backstop is `pdf_stack.require` in `index_pdf` and `PDFExtractor.extract`. MinerU absence at runtime raises a `RuntimeError` rather than silently falling back to formula-stripped extraction. MinerU processes large PDFs in 5-page subprocess batches for memory isolation (prevents OOM on formula-dense documents). Chunk metadata includes `has_formulas` boolean. the three-stage streaming pipeline ([RDR-048](rdr/rdr-048-streaming-pdf-pipeline.md)) buffers through the engine's `nexus.pdf_pipeline`/`pdf_pages`/`pdf_chunks` tables via `db/http_pipeline_client.py` (RDR-186 retired the local `pipeline.db` SQLite buffer); `pipeline_stages.py` implements the concurrent extractor/chunker/uploader stages and orchestrator; every PDF path (streaming, incremental and small) writes a document's chunks together with their owner rows through the multi-batch writer ([RDR-223](rdr/rdr-223-atomic-chunk-plus-owner-write.md)), so a killed client leaves no ownerless chunk and a rerun restarts the document without re-embedding; `checkpoint.py` no longer records a resume point and only supports `nx doctor`'s scan and cleanup of checkpoint files an older client left behind ([RDR-047](rdr/rdr-047-large-pdf-extraction-resilience.md)) |
| **Sensitivity** | `sensitivity.py`, `doc_sensitivity.py`, `sensitive_write.py`, `tables/llm-surfaces.toml`, `tables/llm_surfaces.py`, `commands/catalog_cmds/sensitivity.py`, `commands/catalog_cmds/sensitive_listing.py` | [RDR-243](rdr/rdr-243-first-class-document-sensitivity.md) Phase 1 (input side): the catalog flag `catalog_documents.sensitive` (engine changeset `catalog-047`; one-way, every change audited in `catalog_sensitivity_changes`, set through `POST /v1/catalog/sensitivity`, advertised as `catalog_sensitivity_supported` on `GET /version`). `sensitive_write.py` is the write side shared by `--sensitive` on `nx index pdf`/`md`, `nx dt index`/`capture`, `nx store put` and MCP `store_put(sensitive=True)`: engine capability check before the register call, flag raise on an existing document, bge routing or the `--ack-external-embedder` refusal. `doc_sensitivity.py` is the document-keyed read the pipelines that bypass T3 (aspects, bib and CrossRef enrichment, taxonomy labels, validation sample) ask before they send anything; it reads the catalog row, never a chunk. `sensitivity.py` is the `llm_bound` scope and the `assert_llm_bound` check at the three dispatch roots. `llm-surfaces.toml` is the registry of every surface that sends document text to a model or outside service, the source of the `--sensitive` help, the privacy-policy table and [sensitivity.md](sensitivity.md). `sensitive_listing.py` reads the rows of `nx catalog list --sensitive` without `--owner` from the engine's bounded sensitive list (`GET /v1/catalog/sensitive`, engine-service 0.1.188 or later), then resolves only the tumblers a page needs; there is no fallback to a catalog walk. Phase 1 does not yet filter search results shown to the session model, `nx_answer` or Voyage rerank |
| **Request correlation** | `correlation.py` | The client-side request id ([RDR-167](rdr/rdr-167-cross-tier-observability-correlation.md)): one 32-hex id in a `ContextVar`, bound by the `nx` group callback and the MCP `tools/call` middleware, written on every structlog line and sent to the engine as a header (see § Request correlation) |
| **Data moves** | `data_moves_health.py`, `db/pg_bootstrap/dml_utils.py` | The client side of [RDR-246](rdr/rdr-246-data-moves-are-background-jobs.md) data moves: the superuser bootstrap for dml_utils and the doctor rows. The engine side is `service/.../datamove/` (see § Data Moves) |
| **Export** | `exporter.py` | Collection export/import for T3 backup and migration (.nxexp format) |
| **DEVONthink** | `devonthink.py`, `commands/dt.py` | macOS-only `nx dt` integration verbs ([RDR-099](rdr/rdr-099-devonthink-integration.md)). `devonthink.py` exposes 5 selector helpers (`_dt_selection`, `_dt_uuid_record`, `_dt_tag_records`, `_dt_group_records`, `_dt_smart_group_records`) over a centralised `_run_osascript` spawn; the smart-group helper does an sdef-canonical three-property read (`search predicates` PLURAL + `search group` + `exclude subgroups`) and re-executes the search to honour user-authored scope. `commands/dt.py` is the Click surface: `nx dt index` dispatches per-record by extension (.pdf/.md) into the existing `nexus.doc_indexer` entry points, and `nx dt open` round-trips tumblers/UUIDs back to DT via `open(1)`. Substrate `meta.devonthink_uri` reverse-lookup shipped in 4.17.0 (nexus-srck) |
| **Plans** | `plans/matcher.py`, `plans/runner.py`, `plans/bundle.py`, `plans/session_cache.py`, `plans/loader.py`, `plans/match.py`, `plans/scope.py`, `plans/schema.py`, `plans/seed_loader.py`, `plans/promote.py`, `plans/purposes.py`, `plans/coverage_pool.py` | Plan-centric retrieval stack. `matcher.py`: T1 cosine + PG full-text fallback with [RDR-091](rdr/rdr-091-scope-aware-plan-matching.md) scope filter/re-rank. `runner.py`: `plan_run` executes step DAGs — contiguous operator runs collapse into a single `claude -p` call via the bundle path (v4.10.0). `bundle.py`: operator-bundle module — segmentation, composite-prompt composition with source attribution + deferred-ref rendering, single-dispatch execution, 200k-char size guard with per-step fallback. `session_cache.py`: `plans__session` T1 cosine cache (MiniLM). `loader.py` + `seed_loader.py`: YAML plan loading + seeding of builtin templates. `match.py`: `Match` dataclass contract. `scope.py`: scope normalization + scope-fit weight. `schema.py`: step schema validation. `promote.py`: plan promotion heuristics. `purposes.py`: typed-link purpose registry for `traverse` operator. `coverage_pool.py` ([RDR-250](rdr/rdr-250-multi-hop-answers-past-the-six-chunk-budget.md) pool key scan, behind `NX_ANSWER_POOL_KEY_SCAN`, default off): scans the search step's chunks the generator did not read for entity keys, after the anchors' own keys are resolved, and keeps a candidate key only when the coverage assessment cites its chunk |
| **Console** | `console/` (`app.py`, `threads.py`, `watchers.py`, `config.py`, `routes/`), `commands/console.py` | Embedded web UI (`nx console`). FastAPI/uvicorn server with two panels: Threads (every session's open threads from T2 project `threads` plus the `needs-sam` beads; `threads.py` is the pure parser) and Health. `commands/console.py` handles start/stop lifecycle and PID file management |
| **Search** | `search_engine.py`, `search_clusterer.py`, `scoring.py`, `frecency.py`, `filters.py` | Query, rank, rerank. `scoring.py` applies topic boost (`apply_topic_boost`: same-topic -0.1, linked-topic -0.05). `search_engine.py` does topic grouping (T2 assignments when >50% coverage) with fallback to Ward hierarchical clustering. `filters.py` also contains `sanitize_query()` ([RDR-071](rdr/rdr-071-query-sanitizer-permanence-mode.md)) which strips LLM prompt contamination from search queries before embedding |
| **Context** | `context.py`, `commands/context_cmd.py` | L1 project context cache ([RDR-072](rdr/rdr-072-progressive-context-loading.md)). `generate_context_l1()` builds a ~200 token topic map from taxonomy, cached as flat file at `~/.config/nexus/context/<repo>-<hash>.txt`. Injected by SessionStart hook for agent cold-start acceleration. Auto-refreshed after `taxonomy discover` and `index repo` |
| **Taxonomy** | `db/t2/http_taxonomy_store.py`, `db/t2/taxonomy_compute.py`, `db/t2/http_centroid_store.py`, `commands/taxonomy_cmd.py`, `taxonomy.py` (shim) | HDBSCAN topic discovery from T3 embeddings ([RDR-070](rdr/rdr-070-incremental-taxonomy-clustered-search.md)). T2 tables: `topics`, `topic_assignments`, `taxonomy_meta`, `topic_links`. Centroids on pgvector (`nexus.taxonomy_centroids`, unified single table since RDR-191 Phase 4) via nexus-service (`HttpCentroidStore`) for centroid ANN, since [RDR-155](rdr/rdr-155-pgvector-t3-consolidation.md) P4a.2. `discover_for_collection()` is the shared entry point for CLI and `nx index repo`. `taxonomy_assign_batch_hook` in `mcp_infra.py` fires on every `store_put` batch for incremental assignment. `taxonomy.py` is a backward-compatibility shim that forwards old call sites to `db.taxonomy` |
| **Hooks** | `commands/hooks.py`, `commands/hook.py` | `hooks.py`: Git hook install/uninstall/status, sentinel-bounded stanza management. `hook.py`: Claude Code SessionStart/SessionEnd lifecycle runners |
| **MCP Servers** | `mcp/core.py`, `mcp/catalog.py`, `mcp/connect_marker.py`, `mcp_infra.py`, `mcp_server.py` (shim) | Multi-server MCPServer (mcp 2.x) architecture ([RDR-062](rdr/rdr-062-mcp-interface-tiering.md), [RDR-139](rdr/rdr-139-devonthink-mcp-semantic-linking-sync.md)). `nexus` core server (storage, retrieval, operators, orchestration) + `nexus-catalog` (catalog and link graph); the live tool counts are in [MCP Servers](mcp-servers.md). (The RDR-139 Layer A' `nx-mcp-devonthink` proxy was retired 2026-07-07, nexus-goypg: clients connect to DEVONthink's own MCP server directly; its `dt_incorporate` composite lives on as `nx dt incorporate`.) Short-name convention: catalog tools drop the redundant `catalog_` prefix since the server namespace already provides context. Destructive and maintenance operations are intentionally kept CLI-only (the table is in [MCP Servers](mcp-servers.md)). Backward-compat shim at `mcp_server.py` re-exports every function. `query()` has catalog-aware routing (author, content_type, subtree, follow_links, depth); singletons and test injection live in `mcp_infra.py`. **For the full tool catalog see [MCP Servers](mcp-servers.md).** |
| **Enrichment** | `bib_enricher.py`, `aspect_extractor.py`, `aspect_worker.py`, `commands/enrich.py` | Two enrichment surfaces. (1) Bibliographic via Semantic Scholar (`bib_enricher.py` lookup + `nx enrich bib` CLI). (2) Structured aspects via the LLM backend (`aspect_extractor.py` synchronous extractor, which keeps its own supervised `claude -p` `Popen` when the CLI is the backend and routes through `llm_backend.run_text_sync` when an API backend is; see [Configuration § LLM backend](configuration.md#llm-backend) + `aspect_worker.py` async-queue daemon worker registered as the document-grain post-store hook + `nx enrich aspects` CLI). Aspect extraction is `knowledge__*` only in Phase 1 ([RDR-089](rdr/rdr-089-structured-aspect-extraction-at-ingest.md)); the worker drains `aspect_extraction_queue` and writes to `document_aspects` |
| **Health** | `health.py`, `data_moves_health.py`, `recall_canary_health.py`, `storage_health.py`, `logging_setup.py` | `health.py`: health check data model and runner used by `nx doctor` and `nx console`. `data_moves_health.py` and `recall_canary_health.py` are doctor rows kept out of `health.py` (at its size cap) that read the engine's `GET /v1/status` body the doctor already fetched: the data-move rows (see § Data moves) and the `Recall canary` row. `storage_health.py` is the `Storage` doctor rows (database total, WAL, free space, with the low-headroom warning); unlike those it calls the engine's operator-only `GET /v1/admin/storage` itself. `logging_setup.py`: structured logging configuration for CLI, console, MCP, and hook entry points (stderr + rotating file handler) |
| **Support** | `config.py`, `registry.py`, `corpus.py`, `session.py`, `hooks/`, `ttl.py`, `formatters.py`, `types.py`, `errors.py`, `retry.py`, `bounded_subprocess.py`, `commands/_helpers.py` | Configuration, naming, formatting, session lifecycle, transient-error retry. `bounded_subprocess.py`: the timeout-bounded `subprocess.run` every call site goes through, enforced by a lint ratchet (nexus-t10nc). `_helpers.py`: shared CLI helpers (e.g. `default_db_path()`). (`_provision.py` — ChromaDB Cloud database provisioning — was DELETED at RDR-155 P4b P2; it had zero src callers.) |
| **Procedures (sandboxed Lua)** | `lua_runtime/` (`run.py` `run_script`, `runner.py` `run_procedure`, `library.py`, `header.py`, `static_check.py`, `worker.py`, `supervisor.py`, `limits.py`, `oslimits.py`, `frames.py`, `verbs*.py`), `procedures/*.lua` (shipped library), `.nexus/procedures/*.lua` (repo library, off unless `NX_PROCEDURES_REPO_ROOT=1`), `commands/run_cmd.py` (`nx run`), MCP `procedure_run` | [RDR-242](rdr/rdr-242-sandboxed-lua-runtime.md) and [RDR-240](rdr/rdr-240-procedures-as-sandboxed-lua-scripts.md): a procedure is found by name, its header and arguments checked, its bytecode statically checked, then run in a fresh `python -I` worker under Lua and OS limits, calling only the read-only verbs its header grants |
| **Engine: tuple space** | `service/src/main/java/dev/nexus/service/db/TupleRepository.java`, `.../db/TupleWaitRegistry.java`, `.../db/TupleException.java` + its fifteen subtypes, `.../http/TupleHandler.java`, `.../tuples/` (`TemplateRegistry.java`, `TemplateSchema.java`, `TemplateSchemaParser.java`, `MiniYaml.java`, `TemplateRegistryException.java`) | Java, engine-side ([RDR-205](rdr/rdr-205-linda-tuple-space-over-postgres.md), [RDR-206](rdr/rdr-206-tuple-claim-renew-and-reply-in-ack.md) for `renew` and `ack`'s reply). `TupleRepository` owns the fourteen operations (`out`, `rd`, `rdp`, `in`, `inp`, `ack`, `nack`, `renew`, `release`, `wait`, `registry`, `subspace_list`, `subspace_stats`, `park_stats`) and the claim/sweep SQL; `TupleWaitRegistry` is the per-subspace park/wake mechanism; `TupleHandler` is the `/v1/tuples` HTTP surface, one route per operation; the `tuples/` package loads, validates, and digests the eight templates (`mailbox/<address>`, RDR-211's `board/<topic>`, `queue/<name>`, `lock/<resource>`, RDR-220's `board/ci/<topic>`, RDR-235's literal `aspects`, the engine-only `notice/memory/<project>` of bead nexus-mm7xj, and RDR-265's literal `session/state`) from classpath YAML at boot. See [T2 Domain Stores § Tuple space](#tuple-space-rdr-205-rdr-206-rdr-211) above and [Tuple space](tuple-space.md) for the full reference |
| **Client: tuple space** | `db/t2/http_tuple_store.py` (`HttpTupleStore`, `db.tuples`), `commands/tuple_cmd.py` (`nx tuple`), `mcp/core.py` (thirteen `tuple_*` tools), `health.py` (seven `tuples.*` doctor rows) | Python client ([RDR-205](rdr/rdr-205-linda-tuple-space-over-postgres.md) Phase 2, [RDR-206](rdr/rdr-206-tuple-claim-renew-and-reply-in-ack.md) Phase 2 for `renew` and `ack(reply=)`, [RDR-211](rdr/rdr-211-board-queue-and-lock-tuple-templates.md) for `release`, subscriptions, and the doctor rows). The 8 KB pre-send guard and the fifteen-typed-error mapping live in `http_tuple_store.py`; `nx tuple` and the MCP tools are thin callers with no HTTP of their own. See [Tuple space § Client surface](tuple-space.md#client-surface) |
| **Client: mailbox push delivery** | `mcp/subscriptions.py` (`SubscriptionSet`: per-session mailbox/board subscriptions, T1-persisted, the one delivered mailbox being the bound identity's, RDR-253 Phase 2; the RDR-208 `directory/<name>` lease and the per-session registration file are gone), `mcp/channel.py` (the lifespan waiter: parks `wait` over every subscription from lifespan start, no gate, and pushes a reference; each mailbox stays in the spec every tick with an `announce={interval_s, max}` field, and the engine returns only claimable rows that are due, stamping `announced_at`/`announce_count` in the same statement, so the client keeps no mailbox cursor; a board spec carries `announce.subscriber` (this session's id, `max=1`) and the engine keeps the per-subscriber stamp in `nexus.tuple_deliveries` (bead nexus-q82tk), so the client keeps no cursor for any shape), `mailbox_arm.py` (the SessionStart mailbox line and its bounded, cached tuple-surface probe), `session_marker.py` (the `tuple-watch/session.<claude_pid>` marker `hooks/`'s `session_start` writes on every source), `hooks/mailbox_drain.py` (the `UserPromptSubmit` drain hook, `nx-hook mailbox-drain`, unconditional floor), `tuple_wait.py` and `channel_launch.py` (`nx tuple wait`, the background-task waiter for a session launched without the channel, and the launch-flag read that decides when it applies; RDR-233) | Python client (RDR-211 nexus-rplay.14, superseding [epic nexus-6konb](tuple-space.md#push-delivery-rdr-211-the-channel); RDR-213: the waiter needs no proof and holds no claim). The session's own nexus MCP server parks a `wait` over its subscriptions and pushes a reference through the Claude Code channel; the notification also wakes the `UserPromptSubmit` drain hook, which usually claims, acks and renders the body in that same prompt before the session's turn; a session without the plugin's hooks claims the reference itself with `tuple_in`. The drain hook claims, acks and renders at each prompt regardless, for the identity mailbox only (RDR-253 Phase 2). See [Tuple space § Push delivery](tuple-space.md#push-delivery-rdr-211-the-channel) |

### Builtin plan templates

The plan-centric retrieval stack ships thirteen builtin templates under `conexus/plans/builtin/`. The seed loader (`nexus.plans.seed_loader.load_seed_directory`) upserts them into `PlanLibrary` on first run; idempotent thereafter. Each template pins a `verb` dimension (and usually `scope: global`); the matcher uses verb to filter candidates before cosine ranking.

Grouped by verb:

- **verb=query**
  - `abstract-themes`: CheapRAG community-summary pipeline (`search` → `groupby` → `aggregate` → `summarize`) for theme extraction, topic landscape, and summary-of-findings questions. [RDR-098](rdr/rdr-098-abstract-question-plan-template.md).
- **verb=analyze**
  - `analyze-default`: Cross-corpus synthesis across prose and code. Gathers from both sides, walks reference chains, hydrates candidates, ranks against the caller's intent.
- **verb=research**
  - `research-default`: Concept → prose → implementing code. Walks from RDRs/docs/knowledge into the modules that implement them, then surfaces concrete code context.
  - `citation-traversal`: Trace the citation chain around a seed document. Walks `cites` edges inward and outward, hydrates matches, summarises.
  - `find-by-author`: Author-index lookup. Routes through the catalog's author index, hydrates matching documents, summarises contributions.
  - `type-scoped-search`: Single-content-type semantic search. Resolves the content-type bucket and runs the query against only those collections.
  - `document-discovery`: "Which documents/papers/RDRs exist on X" — a single-step `query()` fast path (nexus-h33x8.6) that returns the matching documents themselves, not a synthesized answer.
  - `corpus-coverage-check`: "Does the corpus have anything on X" — the sibling yes-or-no fast path to `document-discovery`, kept as a separate template so the matcher has two distinct description vectors to rank against.
  - `entity-resolution`: "Which companies were affected by issues in X" — a `discovery/listing` template with `hybrid-factual-lookup`'s steps (search, graph traversal, rank, generate), so an entity-listing request reaches a plan with a coverage boundary instead of the single-query `document-discovery`. Tagged `cosine-only`: matched on similarity at or above the floor, never by the below-floor category route (RDR-147 branch (c)).
- **verb=lookup**
  - `hybrid-factual-lookup`: Factual claim, named entity, or specific data point. Fuses vector recall with FTS lexical match for narrow-target retrieval.
- **verb=document**
  - `document-default`: Documentation authoring or audit. Gathers prose and code touching the area, walks documentation-for edges, hydrates both corpora.
- **verb=review**
  - `review-default`: Change-set critique. Resolves changed files to catalog entries, walks decision-evolution history (RDRs superseded or cited), hydrates the RDR context.
- **verb=debug**
  - `debug-default`: Dev work from a concrete failure. Catalog per-file lookup as the primary link walk; multi-hop graph traversal is delegated to Serena.

The plan-author / plan-inspect / plan-promote templates and their skills were RETIRED at nexus-77cct. They dispatched a `plan_match` MCP tool that has never existed (the server registers `answer_plan_save`, `answer_plan_search` and `answer_plan_delete` only), so nothing ever invoked them successfully — and they were not inert, since their descriptions absorbed any question containing the word "plan" and outranked the plan a caller actually wanted. What they described is `nx answer-plan list` / `nx answer-plan show` / `nx answer-plan hygiene`, which work. `traverse-then-generate` was retired in the same change: it required caller-supplied catalog tumblers, which no question carries.

Every shipped template must be *offerable* — reachable by some question. A template requiring a typed binding that is neither defaulted nor derivable from a question (`nexus.plans.binding_infer`) fails CI in `tests/test_builtin_plans.py`.

## Design Decisions

1. **Protocols over ABCs** -- `typing.Protocol` for structural subtyping, no inheritance coupling.
2. **No ORM client-side** -- Python T2/T3/catalog clients speak HTTP to the engine, never SQL; the engine owns schema via Liquibase-managed Postgres (with a jOOQ-generated codegen layer server-side, `service/pom.xml`). The historical direct-`sqlite3` T2 (WAL + FTS5, stdlib) was the migration source, retired at RDR-158 P4.
3. **Constructor injection** -- Dependencies via constructor, no global singletons.
4. **Ported, not imported** -- SeaGOAT and Arcaneum patterns rewritten in Nexus module structure.
5. **Session-id-scoped T1, service-backed** -- Historically ([RDR-149](rdr/rdr-149-unified-service-registry-substrate.md) P4) the MCP server's chroma lifespan started a per-session ChromaDB HTTP server and published a leased registry record at `~/.config/nexus/t1_addr.<session_id>`; that discovery mechanism retired with the chroma substrate ([RDR-155](rdr/rdr-155-pgvector-t3-consolidation.md) P4b). Today `get_t1_database` routes T1 to `HttpScratchStore` over the one `nexus-service`, scoped by the same Claude session-id (resolved by `nexus.session.resolve_session_id`: `NX_SESSION_ID`, `CLAUDE_CODE_SESSION_ID`, then the process's own identity token file; RDR-253 Phase 2 retired the machine-wide `current_session` file) — child agents and Bash-tool siblings resolve the same session-id and share T1 scratch across the agent tree; concurrent independent windows stay isolated via distinct session-ids. The in-process `NX_T1_ISOLATED=1` opt-out that survived that retirement is itself retired (nexus-4lkmz, Hal determination 2026-07-28: "T1 exists in PG only") — setting it now hard-fails with `T1IsolatedLegRetiredError` instead of opting into a private in-process `InMemoryVectorClient`; a process outside service-mode routing raises `T1ServerNotFoundError` rather than inventing a private store.
6. **MCP tools over agent-spawns for utility operations** ([RDR-080](rdr/rdr-080-retrieval-layer-consolidation.md)) -- Operations that formerly required spawning a named agent are now MCP tools that execute in-process. The superseded agent files (`knowledge-tidier`, `plan-auditor`, `plan-enricher`) were deleted outright (nexus-cnzei.4), not retained as stubs.

   **Boundary rule**: If an operation can be expressed as a deterministic function of its inputs and completes in under one API call, it is an MCP tool. If it requires multi-turn reasoning, tool selection, or context accumulation across turns, it is an agent.

   | Capability | Before [RDR-080](rdr/rdr-080-retrieval-layer-consolidation.md) | After [RDR-080](rdr/rdr-080-retrieval-layer-consolidation.md) |
   |------------|---------------|---------------|
   | Knowledge consolidation | `knowledge-tidier` agent | `mcp__plugin_conexus_nexus__nx_tidy` |
   | Plan audit | `plan-auditor` agent | `mcp__plugin_conexus_nexus__nx_plan_audit` |
   | Bead enrichment | `plan-enricher` agent | `mcp__plugin_conexus_nexus__nx_enrich_beads` |
   | Multi-step retrieval | `query-planner` + `analytical-operator` agents | `mcp__plugin_conexus_nexus__nx_answer` |
   | PDF indexing | `pdf-chromadb-processor` agent | `nx index pdf` CLI / direct ingest |

   When authoring agent/skill instructions, always use the full MCP tool name (`mcp__plugin_conexus_nexus__<tool>`) — short names fail at runtime.

   See [MCP Tools vs Agents](exploration/mcp-vs-agents.md) for the full boundary rule, the stub-agent pattern, and guidance on where to place new capabilities. See [Plan-Centric Retrieval](plan-centric-retrieval.md) for how `nx_answer` + the plan library replaced the earlier retrieval-agent chain.

7. **A typed 4xx body names its cause in `reason`** (nexus-bgvnx) -- the engine's typed error bodies carry a stable, machine-readable top-level `reason` beside the human `error` prose, and a client decides on `reason`, never on the prose. `HttpUtil` lists these values (and one more, `embedding_profile_mismatch`, 422, is defined in `CollectionRegistration` for a registration whose `embedding_model` disagrees with the tenant's embedding profile): `unregistered_collection` (422), `ownerless_chunk_write` (422), `quarantine_restore_busy` (503), `quarantine_sibling_not_quarantine` (409), `collection_model_mismatch` (409), `collection_superseded` (409), `unknown_collection_id` (404), `collection_id_mismatch` (500, or 409 when a request named both an id and a label that no longer agree), `rename_refused` (409, with `missing`), `rename_path_mismatch` (409), `rename_busy` (503), `rename_not_in_registry` (409), `collection_label_ambiguous` (409), `collection_busy` (409), `label_reserved` (409), `restore_origin_unregistered` (409), `unregistered_embedding_model` (422), `model_partition_missing` (500), `tenant_partition_missing` (500) and `tenant_creation_busy` (503). `nexus.db.engine_reasons` is the client's single copy; the file is the list of record for what the client knows (a client without a case for a reason reads its 409 as a failed call and shows the engine's message). The 409 bodies that predate the rule keep their own `status` key (`conflict_running`, `stale_run`); they are grandfathered, not renamed. The vocabulary lives in `HttpUtil.sendTypedDbError`'s javadoc (engine); a body with no `reason` is an older engine, and only then may a client fall back to matching wording.

### T1's scopes and the CLI/MCP split-brain (nexus-aj564)

Rule of record, full text, mechanism and measured history: JDR-001
(`docs/rdr/joint/JDR-001-t1-three-scopes.md`). In brief: T1 is one
PG-backed store reached through four scopes that exist at once (the fourth,
identity scratch `identity:<id>`, is RDR-253 Step 2's; below is about the
other three). MCP-tool
T1 is scoped to the session id leased at MCP-server spawn and moves only
when the SessionStart hook's `/clear` or `/resume` handoff marker is
consumed by the MCP lifespan's watcher (nexus-d76vc, one poll tick, old
rows strand rather than migrate). `nx` CLI T1 follows the current
transcript session's live lease, fails loud on an explicit session id
with no lease (nexus-f7xyq), and falls through to a shared CLI identity
only on a bare invocation. The session id comes from
`nexus.session.resolve_session_id` (`NX_SESSION_ID`, `CLAUDE_CODE_SESSION_ID`,
then the process's own identity token file); the machine-wide
`~/.config/nexus/current_session` file, last-writer-wins and never a
per-conversation value, is retired (RDR-253 Phase 2) and nothing reads it. An
MCP server that Claude Code did not start (Cursor, Gemini) has none of
the three, so it has no T1 scope (nexus-xs7fp). `nx-mcp-codex` is the exception:
Codex sends `_meta.sessionId` with every call, and the server mints a T1 session
per thread tree from it, with no `NX_SESSION_ID` needed (JDR-001 amendment
2026-12-15). T2 attribution resolves
through `resolve_session_id` too, so such a server's rows carry a NULL session
label, and operator dispatch resolves its parent session the same way
(nexus-d8yul). Consequences: durable
write-back goes to T2, and an agent's write-back is declared lost only
after the agent has terminated.

## Heritage

| Tool | What Nexus borrows |
|------|-------------------|
| **mgrep** | UX patterns, citation format, Claude Code integration |
| **SeaGOAT** | Git frecency scoring, hybrid search, persistent server |
| **Arcaneum** | PDF extraction + chunking pipelines, RDR process |

The storage stack (Postgres 19 + pgvector behind the native nexus-service, with server-side bge-768 / Voyage embedding) and the indexing layers are Nexus's own.

