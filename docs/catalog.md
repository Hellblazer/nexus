# Document Catalog

The catalog tracks every document nexus knows about and the relationships between them. Think of it as the index card system for your knowledge base — search by metadata, browse by relationship, trace provenance.

While T3 stores document *content* as vector embeddings, the catalog stores document *metadata* (title, author, collection) and *relationships* (citations, implementations, supersedes). Together they answer questions that neither can answer alone: "what cites this paper, and what are those papers about?"

## Setup

None needed. The catalog lives in the nexus service's Postgres and is
provisioned by `nx init` with everything else — `search`, `show`, `links`,
and content-hash spans work as soon as documents are indexed. (`nx catalog
setup` was the retired local-catalog bootstrap; running it now prints a
guided refusal.)

## Find documents

```bash
nx catalog search "schema mappings"     # by title
nx catalog search "Fagin"               # matches title, author, corpus, file path
nx catalog list                          # browse all entries
nx catalog list --type paper             # filter by content type
```

This is metadata search (fast, exact), not semantic search. Use `nx search` for content-level queries. Use `nx catalog search` to find *which documents exist* and *which T3 collections they're in*.

## Show a document

```bash
nx catalog show "Inverting Schema Mappings"
nx catalog show 1.8.14                   # same thing, by tumbler
```

Shows full metadata plus all links in and out. The tumbler is a permanent address — once assigned, it never changes, even if the document is deleted.

## Point one document at another (aliases)

When a document acquires a second catalog entry for the same bytes — a
re-registration under a changed path, a recovered file whose `source_uri`
pointed somewhere that no longer exists — you can alias the older entry to the
newer one instead of deleting it:

```
mcp__plugin_conexus_nexus-catalog__update(tumbler="1.35.8", alias_of="1.35.9")
```

`show` and `resolve` follow the chain server-side, so showing the aliased entry
returns the canonical one and retrieval stops surfacing both. Nothing is
removed: the aliased tumbler keeps working as an address, and links pointing at
it still resolve. That is the difference between aliasing and deleting — a
delete takes the entry's inbound links with it.

Aliasing is the right move when two entries are provably the same document
(compare their `index_content_hash`). When they are different documents that
merely share a path, the tool you want is `nx catalog links-for-file`, which
lists every document registered at that path rather than silently picking one.

Reachable from the MCP `update` tool (above) and from Python
(`HttpCatalogClient.set_alias`). `nx catalog update --alias-of` (nexus-bt8w8)
sets only the alias pointer — it does not move `source_uri` and does not
remap the duplicate's links onto the canonical, so a second entry can still
surface in search results and its links can still point at the alias
instead of the canonical. For the recovery case (a genuine duplicate
registration), use `nx catalog merge` below instead.

## Merge duplicate entries

```bash
nx catalog merge <duplicate> <canonical>
```

Collapses `duplicate` into `canonical` in one transaction (nexus-z4rpi,
7.58.0). The engine moves the duplicate's `source_uri` onto the canonical
(only when the canonical currently lacks a durable one), aliases the
duplicate to the canonical, and remaps every catalog link touching the
duplicate onto the canonical — renamed in place, folded into an existing
canonical-side link if the rewrite collides with one (the same
`co_discovered_by` merge `nx catalog link` performs), or dropped if the
rewrite would make it a self-link. Either the whole thing lands or nothing
does. Refuses with a clean error on a self-merge, either tumbler not found
(including a tumbler in a different tenant), a duplicate already aliased to
some other canonical, or a merge that would close an alias cycle.

This replaces the manual three-call recipe (`--source-uri ''` on the
duplicate, `--source-uri` on the canonical, `--alias-of` on the duplicate)
that a failure between any two calls could tear. Reach for
`nx catalog update --alias-of` by itself only when you deliberately want
just the pointer set, not the full merge.

## Explore relationships

```bash
nx catalog links "Core Schema Mappings"              # all links to/from
nx catalog links "Core Schema Mappings" --depth 2    # two-hop traversal
nx catalog links --type cites                        # all citation links
nx catalog links --created-by bib_enricher           # links by creator
```

Without a positional argument, `links` queries the full link table with filters. With a positional argument, it does BFS graph traversal from that document.

## Create links

```bash
nx catalog link "Paper A" "Paper B" --type cites
nx catalog link 1.1.5 1.2.3 --type implements
```

Both arguments accept titles or tumblers. Link types: `cites`, `implements`, `supersedes`, `quotes`, `relates`, `comments`, `formalizes`, plus `same-as` (written by the content-hash dedup pass), `contains` and `describes`, which the graph traversal includes by default; the type is free text, so any other string is accepted. `implements-heuristic` is a legacy type: the indexer pass that wrote it has been off since engine v0.1.57 and nothing writes it now, though you may still create or query it by hand.

Duplicate links are merged — the second creator is recorded in `co_discovered_by`. Linking to a deleted or non-existent document (a **dangling endpoint**) is refused by the engine (>= v0.1.61, nexus-9ssih) with a clear error naming both endpoints — older engines that don't emit the `dangling_endpoint` code accept the link silently. Bypassing the refusal (`allow_dangling=True`) is Python-API-only (`HttpCatalogClient.link()`); the `nx catalog link` CLI command has no flag for it.

### Spans (sub-document references)

Links can point to specific passages:

```bash
# Document-offset span (preferred — survives re-chunking of unchanged text):
nx catalog link "Paper A" "Paper B" --type quotes \
  --from-span "$(nx catalog span "Paper A" --passage 'the quoted words')"

# Content-addressed chunk span (does not survive re-chunking):
nx catalog link "Paper A" "Paper B" --type quotes \
  --from-span "chash:a1b2c3d4e5f6...64hexchars"

# Positional spans (legacy):
nx catalog link "Paper A" "Paper B" --type quotes --from-span "100-105" --to-span "42-57"
```

Span formats:

- `42-57` — line range (positional)
- `3:100-250` — chunk 3, characters 100-250 (positional)
- `chash:<sha256hex>` — content-addressed chunk identity (64-char SHA-256 hex)
- `chash:<sha256hex>:<start>-<end>` — character range within a content-addressed chunk
- `dchash:<sha256hex>:<start>-<end>` — character offsets in the document's canonical text, hashed as a whole (preferred; make one with `nx catalog span`)

A `dchash:` span survives re-chunking of unchanged text, because it names offsets in the document and not a chunk. A `chash:` span does not: re-chunking changes the chunk's text and so its hash. Position-based spans may become stale after re-indexing. `nx catalog link-audit` reports `dchash:` spans that no longer resolve. `nx catalog show` resolves span text inline when available.

## How it gets populated

You don't have to register documents manually. Every indexing pathway does it automatically:

| Command | What gets registered |
|---------|---------------------|
| `nx index repo .` | Code files, prose, RDRs — plus auto-generates `implements` links from each RDR to the code files it names by path (`filepath_extractor`), RDR-to-RDR links from RDR frontmatter (`rdr_dependency_extractor`), and topic links |
| `nx index pdf paper.pdf` | PDF with title, author, page count |
| `nx index rdr .` | RDR documents with frontmatter titles |
| `nx index md file.md` | Markdown documents |
| `nx enrich bib <collection>` | Adds Semantic Scholar or OpenAlex metadata (bib columns and the paper's reference list) to each document's catalog row, then auto-generates `cites` links between enriched papers |
| `nx enrich aspects <collection>` | Extracts structured per-paper aspects (RDR-089) into T2 ``document_aspects`` |
| MCP `store_put` | Knowledge entries stored by agents |

`nx enrich bib` creates the citation links itself when it enriched at least one document (it prints the count). A reference matches a paper only within one id space: a Semantic Scholar id against a paper enriched by Semantic Scholar, an OpenAlex id against one enriched by OpenAlex. `nx catalog generate-links` re-runs the scan, for example after enriching a second collection with the other backend's ids.

### Taxonomy and topic links

After each `nx index repo` run, the indexer auto-triggers `compute_topic_links` (from `nexus.commands.taxonomy_cmd`) for each indexed collection. This computes inter-topic link edges — which topics co-occur in documents — and persists them to the `topic_links` T2 table. The search engine uses these edges for semantic clustering. No manual step needed; the catalog must be initialized for topic links to populate.

## Agent use

Agents access the catalog through the enhanced `query` MCP tool, which handles catalog routing internally:

```
query(question="schema mappings", author="Fagin")           # author-scoped
query(question="indexing pipeline", content_type="code")     # type-scoped
query(question="architecture", subtree="1.1")                # subtree-scoped
query(question="related work", follow_links="cites")         # citation-enriched
```

For simple scoped queries, `query()` with catalog params is a single MCP call — no agent dispatch needed. For complex analytical queries (compare, extract, generate), call `mcp__plugin_conexus_nexus__nx_answer` directly — it runs `plan_match` against the library, executes the best match via `plan_run`, and falls through to an inline planner on miss. The former `/conexus:query` skill pointer to `nx_answer` was retired (RDR-080 consolidation replaced the earlier query-planner + analytical-operator agent pair).

Individual catalog MCP tools on the `nexus-catalog` server use short names without the `catalog_` prefix (since RDR-062). The 10 registered tools are: `search`, `show`, `list`, `register`, `update`, `link`, `links`, `link_query`, `resolve`, `stats`. Full names follow the pattern `mcp__plugin_conexus_nexus-catalog__<tool>` (e.g., `mcp__plugin_conexus_nexus-catalog__search`). Three operations (`catalog_unlink`, `catalog_link_audit`, `catalog_link_bulk`) are demoted — they are plain Python functions not exposed on the MCP surface.

Agents also create links during their work — the debugger creates `relates` links between findings, and the developer creates `implements` links to RDRs. The `nx_tidy` MCP tool (formerly the knowledge-tidier agent, RDR-080) is read-only: it reports a consolidated summary and suggested actions but performs no writes, `supersedes` links included — a caller acts on its suggestions manually.

## Link types

| Type | Meaning | When to use | Created by |
|------|---------|-------------|------------|
| `cites` | Citation reference | Paper A references Paper B | `nx enrich bib` (auto), agents, manual |
| `implements-heuristic` | Code→RDR (legacy) | Written by an indexer pass turned off at engine v0.1.57 (nexus-ybj1b); existing edges remain and graph traversal excludes them by default | Nothing writes it now |
| `implements` | Code→RDR (confirmed) | Code intentionally realizes a design doc | Indexer hook when an RDR names the file's path (`filepath_extractor`), developer agent, manual |
| `supersedes` | Document replaced by another | Retiring old doc, consolidating duplicates | RDR close, `nx_tidy` MCP tool, manual |
| `relates` | Related findings | Cross-cutting concerns, similar topics | Debugger, deep-analyst, manual |
| `quotes` | Direct quotation with spans | Citing a specific passage as evidence | Manual |
| `comments` | Commentary or annotation | Metadata notes about a document | Manual |
| `formalizes` | Progressive formalization | A higher-level representation (e.g., extracted entities, RDF triples) formalizes a raw L0 text chunk | RDR-057 progressive formalization, agents |

**Choosing the right type:** Use `cites` for bibliographic references. Use `implements` when code directly realizes a design (not just mentions it — that's `relates`). Use `supersedes` when one document fully replaces another. Use `quotes` when you need to pin a specific passage with a span reference. Use `formalizes` when creating a higher-abstraction representation that points back to its raw source (multi-representation equivalence per RDR-057).

Every link carries `created_by` provenance — you can always tell who asserted a relationship and filter by it:

```bash
nx catalog links --created-by bib_enricher    # all auto-generated citation links
nx catalog links --created-by user            # all manually created links
```

Conventional `created_by` values:

- `bib_enricher` — Semantic Scholar lookup created a `cites` from a citation match
- `filepath_extractor` — the indexer hook found a source file path in an RDR and emitted `implements` (RDR to that file's document)
- `rdr_dependency_extractor` — the indexer hook read `supersedes`, `superseded_by`, `parent_rdr` and `related_rdrs` off RDR frontmatter
- `content_hash_dedup` — emitted `same-as` between documents with identical content
- `dt_similar`, `dt_link` — `relates` edges from DEVONthink's See Also and its record links (`nx dt index`)
- `index_hook` — the looser indexer pass; emitted `implements-heuristic` (code to RDR) on a path or module-name match. Legacy: the pass was turned off at engine v0.1.57 (nexus-ybj1b) and nothing writes the type now; existing edges remain and graph traversal excludes them by default (nexus-6ppk)
- `user` — authored via `nx catalog link` (or the MCP `link` tool)
- `auto-linker` — created at storage time from T1 link-context (RDR-053 storage-boundary auto-linker)

When auditing graph traversal, prefer `created_by IN ('bib_enricher', 'filepath_extractor', 'user')` over heuristic creators.

`catalog_links.link_type` is free text: no enum or CHECK constrains it (`catalog-001-baseline.xml`), so a write with any type succeeds. What a release knows is two allow-lists, which must be kept in step: `_KNOWN_LINK_TYPES` in `src/nexus/plans/purposes.py` (plans that name a type outside it warn and drop it, so future releases don't break old plans) and `DEFAULT_GRAPH_LINK_TYPES` in `service/src/main/java/dev/nexus/service/db/CatalogRepository.java` (the types a traversal that names none follows). A type outside the Java list is stored and returned by `link_query`, but an engine graph traversal that names no types does not follow it. To add a new type: add it to both lists (the Java one ships in an engine release), decide on `created_by` provenance, and update `conexus/plans/purposes.yml` if any existing purpose should include it.

## Purposes (link-type aliases)

A **purpose** is a human-named alias for a list of catalog link types. Plan templates declare `purpose: <name>` instead of an explicit `link_types: [...]` list so the same template stays correct as new link types ship. The registry lives at `conexus/plans/purposes.yml`; project overrides may add purposes in `.nexus/plans/purposes.yml`.

| Name | Resolves to | When to use |
|------|-------------|-------------|
| `find-implementations` | `implements`, `implements-heuristic` | Walk from a design/RDR to the code modules that implement it (`implements-heuristic` is legacy edges only; nothing writes new ones) |
| `decision-evolution` | `supersedes`, `cites` | Walk back through the decision history (RDRs that supersede or cite each other) |
| `reference-chain` | `cites`, `quotes` | Walk citation chains across docs and papers |
| `documentation-for` | `implements`, `implements-heuristic` (legacy edges only), `cites` | Inverse of `find-implementations`: code back to docs that describe it |
| `soft-relations` | `relates`, `comments` | Loose semantic associations; lower-confidence than `find-implementations` |
| `all-implementations` | `implements` | Strict-only — excludes `implements-heuristic`. For audits that need verified mappings |
| `factual-evidence` | `cites`, `implements`, `relates` | Walk from a paper, RDR or chunk to the documents that cite it, implement it or relate to it; the graph context the `hybrid-factual-lookup` plan builds for factual questions |

`resolve_purpose("find-implementations")` returns the link-type list filtered against the catalog's known set. Unknown purpose name returns an empty list (traverse short-circuits). Unknown link type within a known purpose is dropped with a structured warning; the valid subset is returned.

The `traverse` MCP tool enforces mutual exclusion: passing both `link_types` and `purpose` returns an error instead of running a half-resolved walk.

## Topic taxonomy

Nexus automatically discovers topic clusters across your indexed documents, labels them with human-readable names, and uses them to improve search quality. Topics live in T2 (engine Postgres, `HttpTaxonomyStore`); centroids are served through pgvector via `nexus-service` (`HttpCentroidStore`, one unified `nexus.taxonomy_centroids` table with three nullable typed embedding columns since RDR-191 Phase 4 — previously three per-dim tables `taxonomy_centroids_{384,768,1024}`) since RDR-155 P4a.2. Centroid reads (ANN assignment) and writes both go through `HttpCentroidStore`; Chroma is not a live substrate in any mode (RDR-155 P4b, shipped 2026-07-25).

```bash
nx taxonomy discover --all        # discover topics for all T3 collections
nx taxonomy status                # see what was discovered
nx taxonomy review                # interactive: accept, rename, merge, delete, skip
nx taxonomy label                 # batch re-label pending topics with Claude haiku
nx taxonomy project <src>         # cross-collection projection (RDR-075/077)
```

| Command | Description |
|---------|-------------|
| `nx taxonomy status` | Overview: collections, topic count, coverage, review state |
| `nx taxonomy discover -c NAME` | Discover for a single collection (`--force` to re-cluster) |
| `nx taxonomy list` | Topic tree with doc counts |
| `nx taxonomy show ID` | Documents assigned to a topic |
| `nx taxonomy review` | Interactive: accept, rename, merge, delete, skip |
| `nx taxonomy assign DOC LABEL` | Manually assign a document to a topic |
| `nx taxonomy rename OLD NEW` | Rename a topic |
| `nx taxonomy merge SOURCE TARGET` | Merge source topic into target |
| `nx taxonomy split LABEL --k N` | Split a topic into N sub-topics via KMeans |
| `nx taxonomy links` | Show inter-topic relationships from catalog link graph |
| `nx taxonomy rebuild -c NAME` | Full rebuild (preserves operator labels via centroid matching) |
| `nx taxonomy hubs` | Detect generic-pattern hub topics via DF + ICF |
| `nx taxonomy audit -c NAME` | Projection-quality report |

### Search integration

Topic taxonomy improves search through three mechanisms:

- **Topic boost** — results that share a topic cluster receive a distance reduction (same topic: -0.1; linked topics via catalog graph: -0.05). Automatic, no parameter needed.
- **Topic grouping** — when `search()` is called with `cluster_by="semantic"`, Nexus groups results by topic label. Falls back to Ward hierarchical clustering when topic coverage is below 50%.
- **Topic-scoped search** — pre-filter results to a specific topic: `search(query="extraction pipeline", topic="Math-aware PDF Extraction")`.

### Cross-collection projection

`nx taxonomy project` maps chunks from one collection against topic centroids in other collections, creating `assigned_by='projection'` rows that surface cross-domain connections (e.g., RDR docs matching the code that implements them). Each projection row stores the raw cosine similarity plus `source_collection` and `assigned_at`.

Default thresholds when `--threshold` is omitted, by the source collection's catalog content type (its name's prefix only when no catalog row backs it or the row read fails):

| Content type | Default |
|---|---|
| `code` | 0.70 |
| `knowledge` | 0.50 |
| `docs`, `rdr` | 0.55 |

`--use-icf` computes Inverse Collection Frequency per target topic and suppresses hubs (topics appearing in nearly every source) before threshold filtering. For the operator guide, calibration loop, and troubleshooting, see [taxonomy-projection-tuning](exploration/taxonomy-projection-tuning.md).

### Configuration

In `.nexus.yml`:

```yaml
taxonomy:
  auto_label: true                       # Label through the LLM backend (default)
  local_exclude_content_types: [code]    # Skip code collections in local mode (general-purpose local embeddings cluster code poorly)
  local_exclude_collections: []          # Glob patterns on collection labels to skip in local mode
```

| Key | Default | Description |
|-----|---------|-------------|
| `auto_label` | `true` | Auto-label topics after discover through the LLM backend (the `claude` CLI, an `anthropic_api_key`, or `openai_compat`). Set `false` to keep c-TF-IDF labels. |
| `local_exclude_content_types` | `["code"]` | Content types to skip in local mode, matched against each collection's catalog row, never its name. Cloud mode ignores this setting. |
| `local_exclude_collections` | `[]` | Glob patterns on collection labels to skip in local mode. Cloud mode ignores this setting. Setting it (even to `[]`) without `local_exclude_content_types` makes your config own the exclusion, so `[]` enables code taxonomy locally. |

### Local vs cloud quality

| Mode | Embedding model (server-side) | Code quality | Document quality |
|------|----------------|-------------|-----------------|
| Local, keyless (default) | bge-768 (ONNX, via nexus-service) | Poor (excluded by default) | Good (8 topics from 120 docs) |
| Local, keyed (`NX_VOYAGE_API_KEY`, nexus-umm29) | Voyage 1024d | Expected to match cloud (same model) — not separately measured | Expected to match cloud (same model) — not separately measured |
| Cloud | Voyage 1024d | Excellent (124 topics from 5K chunks) | Excellent (88 topics, 78% assigned) |

### How it works

> **Note:** The whole taxonomy runs on the nexus-service backend: embeddings are
> read server-side and topics + centroids persist through the service
> (nexus-7ydks), and `nx taxonomy split`, `nx taxonomy project`, and the
> automatic cross-collection projection pass run there too (their
> service-backend refusal was removed at nexus-i711w).

After `nx index repo` (or `nx taxonomy discover --all`):

1. **Fetch embeddings** from each T3 collection
2. **Cluster** via HDBSCAN density-based clustering (`min_cluster_size=5`)
3. **Label** each cluster with c-TF-IDF keywords, refined via Claude haiku
4. **Store** topics in T2 and centroids in pgvector (`nexus.taxonomy_centroids`, unified since RDR-191 Phase 4) via `nexus-service` (`HttpCentroidStore`, RDR-155 P4a.2)

From then on, every `store_put` auto-assigns the new document to its nearest topic via centroid lookup, every search call boosts results sharing a topic cluster, and operator-curated labels survive rebuilds via centroid-matching merge (similarity > 0.8 transfers the old label).

## Span lifecycle and staleness

Spans identify specific passages within documents. The formats have different durability characteristics:

| Format | Survives re-chunking? | When to use |
|--------|----------------------|-------------|
| `42-57` (line range) | Yes, but line-grained and unstamped: it points at the wrong text if the file changes | Quick references to source files you control |
| `3:100-250` (chunk:char) | No — chunk boundaries shift on re-indexing | Rare; prefer `dchash:` instead |
| `chash:<sha256hex>` | No — re-chunking changes the chunk's text, and so its hash | A whole chunk, while its text is unchanged |
| `chash:<sha256hex>:<start>-<end>` | No — same reason | Character range within a content-addressed chunk |
| `dchash:<sha256hex>:<start>-<end>` | Yes, for unchanged text | Preferred for durable passage references |

**What happens when spans go stale:** If you re-index a document, positional spans (`42-57`, `3:100-250`) may point to the wrong text, and a `chash:` span stops resolving once re-chunking changes its chunk. A `dchash:` span keeps resolving while the document's text is unchanged, and stops (status `changed`) when the text is edited.

**Detecting stale spans:** Run `nx catalog link-audit` (the `catalog_link_audit` operation is CLI-only since RDR-062 — demoted from the MCP surface). The audit reports:
- `stale_dchash` — one row per `dchash:` span that no longer resolves, with `from_tumbler`, `to_tumbler`, `link_type`, `side` (`from` or `to`), `span` and `status`
- `stale_dchash_count` — the number of rows

The `status` is one of `malformed` (the span does not parse), `missing` (the document is gone), `unreadable` (no source file, or it cannot be read or is not UTF-8), `changed` (the source text differs from the one the span was minted on) or `out_of_range` (the span reaches past the end of the text). Both keys are always present, `[]` and `0` when no link carries a `dchash:` span. Positional and `chash:` staleness is no longer reported.

The report reads each document's source file by path, so it describes the machine it runs on: run it where the source files are. An engine error fails the audit instead of listing spans as stale.

**Recommendation:** Use `dchash:` spans for any link you expect to survive re-chunking (`nx catalog span` makes one). Existing positional and `chash:` spans keep working; `link-audit` does not check them.

## How it's stored

The catalog lives in the nexus service's Postgres database — a Liquibase-managed schema (documents, links, aliases) behind row-level security — reached through `HttpCatalogClient` via the `make_catalog_reader`/`make_catalog_writer` factories (the same `nexus-service` that serves T2 and T3). There is no local event log, no per-class JSONL files, and no local SQLite projection: the local git/JSONL/`.catalog.db` catalog described in older docs was deleted at RDR-158 P4 (nexus-i711w terminal deletion). You never touch a local catalog directory — every write lands in Postgres directly, and every read comes from there too.

### Tumbler addressing

Every document gets a permanent hierarchical address called a **tumbler**. The format is `store.owner.document[.chunk]`:

| Segment | Meaning | Example |
|---------|---------|---------|
| Store | Installation (always `1` for a single nexus instance) | `1` |
| Owner | Repository or knowledge source (auto-assigned per repo) | `1.2` |
| Document | Sequential number within the owner (monotonically increasing) | `1.2.5` |
| Chunk | Optional — specific chunk within the document | `1.2.5.3` |

**Examples:**
- `1.1.42` — Document 42 from owner 1 (e.g., your main repo)
- `1.2.5.3` — Chunk 3 of document 5 from owner 2 (e.g., a paper collection)
- `1.1` — Owner-level address (refers to all documents under that owner)

Tumblers are assigned once and never reused. If you delete document `1.2.5`, the number 5 is retired — the next document under that owner gets `1.2.6`. This means any external reference to a tumbler remains valid indefinitely.

Tumbler comparison uses integer ordering with parent-before-child semantics: `1.1.3 < 1.1.3.0 < 1.1.10`. The `sorted()` function produces correct document ordering.

### Compaction (retired)

There is no client-side compaction step anymore — `nx catalog compact` and the automatic `defrag()` that used to run during `nx catalog sync` were JSONL-file operations, and both the files and `sync` retired with the local catalog (RDR-158 P4 / catalog-git-DECISION Option C). Deleted documents are tombstoned directly in Postgres; there is nothing to periodically rewrite.

## Durability

The catalog is as durable as the nexus service's Postgres — the same database that holds T2 and (for local-service users) T3. Local-service installs (local nexus-service, bge-768) have the catalog on the same disk as T3 content; managed-cloud installs (hosted nexus-service with pgvector + Voyage AI) have the catalog in the same managed Postgres as T3 content. Either way there is a single system of record — not a local catalog durability layer separate from where your content lives. `nx catalog sync` / `nx catalog pull` (git commit/push/pull of a local JSONL mirror) are retired; back up the service's Postgres the way you would any other database.

## Admin and maintenance

### Link health

```bash
nx catalog link-audit
```

Reports link graph health: total counts by type and creator, orphaned links (pointing to deleted documents), duplicate links, and stale `dchash:` spans (`stale_dchash` and `stale_dchash_count`, one row per span whose status is not `ok`). Positional and `chash:` spans are not checked; see [Span lifecycle and staleness](#span-lifecycle-and-staleness).

Orphaned links are kept as historical record — they are not auto-deleted. Use `link-bulk-delete` to clean them up if needed.

### Cross-project source_uri guard (nexus-3e4s, nexus-e7cys)

The guard is enforced **engine-side** (`CatalogRepository.deriveSourceUri`'s 5-arg overload), not by a local `Catalog` class — the local SQLite catalog was deleted at RDR-158 P4, and `HttpCatalogClient` against the engine's PG is the only substrate. `POST /doc/register` and `POST /doc/register_many` enforce the invariant: for `repo` owners with a `repo_root`, an explicit `source_uri` must resolve inside that root. A `file://` URI that lands outside the owner's tree is rejected with a 400 naming both URIs. This is the load-bearing guard against the contamination class that produced ~6,500 mis-attributed rows in the wild: entries whose `source_uri` pointed at one project's tree but were attributed to a different project's owner, silently breaking aspect extraction.

The check is deliberately **lexical**, not realpath-resolving: the engine has no meaningful relationship to the calling client's filesystem, so resolving symlinks server-side would mean resolving against the wrong machine (or coincidentally matching an unrelated path that happens to exist on the server host). The pre-RDR-158 local arm's symlink tolerance (e.g. macOS's `/private/var` vs `/var`) is deliberately not restored here — normalize-then-prefix is the honest engine-side equivalent.

**Known gap:** the local arm also re-validated `source_uri` on every `Catalog.update()` call, not just `register()`. That update-time re-validation has not been restored on the engine — an in-place row whose URI already exists is not re-checked on a plain field update. Register-time enforcement (below) is the current state; closing the update-time gap is unstarted work, not a silent regression to paper over.

The guard skips:

- Curator owners (legitimately span sources: papers, mirrored docs, etc.).
- Pre-RDR-060 repo owners with empty `repo_root` (back-compat).
- Non-`file://` URIs (`nx-note://`, `https://`, `x-devonthink-item://`). They have no filesystem identity to compare.
- Empty `source_uri`. Synthesized records with no path identity.

`nx catalog backfill` rebuilds catalog entries from T3 metadata after data recovery. Backfill goes through the same `register()` boundary as live indexing, so the guard fires on the disaster-recovery path as well: an `rdr__*` collection whose suffix matches a registered repo is attributed to that repo's owner (not a curator), and any source path outside the owner's `repo_root` is rejected.

To detect or remediate pre-existing contamination see [`nx catalog audit-membership`](cli-reference.md#nx-catalog-audit-membership), including `--all-collections` for a single-shot health check across the entire catalog.

Set `NEXUS_CATALOG_ALLOW_CROSS_PROJECT=1` in the **client's** environment to bypass the guard for emergency recovery only — never the right answer for normal indexing. The client (`HttpCatalogClient.register` / `.register_many`) reads this env var and forwards it on the wire as an `allow_cross_project` request field, since the engine process has no access to the client's environment; an explicit `allow_cross_project` kwarg on a `register()` call always wins over the env-var default. The engine logs `event=cross_project_source_uri_override_used` whenever the override actually bypasses a check that would otherwise have failed, so the bypass leaves an audit trail.

### Backfill and recovery

```bash
nx catalog backfill            # re-populate catalog from T3
```

`backfill` re-discovers documents from existing T3 collections and registered repos without re-indexing. Use after data recovery or if the catalog gets out of sync with T3.

#### Recovery bundle: `nx catalog export` / `nx catalog import`

```bash
nx catalog export recovery.jsonl    # BEFORE a reinstall
nx catalog import recovery.jsonl    # after the reinstall + re-index
```

Carries the two things a reinstall cannot regenerate: the **link graph**
(cross-collection, and tumblers are NOT stable across reindex) and
**store_put-origin knowledge content** (whose only copy is its indexed
chunks). One human-inspectable JSONL file: a header line, then
`collection` records (format 3), `knowledge_doc` records, then `link` records.

Locked format decisions (design of record: T2
`nexus/design-xn3fr-recovery-bundle.md`, GH #1419 Issue 9):

- **Identity is `source_uri`, never tumblers.** Knowledge records also
  carry `(collection, title)` so import re-derives the synthesized
  identity under the target install's collection set (works across an
  embedding-mode change).
- **Format 3 carries each collection's registry row** (RDR-229 P3.9). Every
  collection that holds a note, when the engine reports its id, gets a `collection` record (`collection_id`,
  label, `content_type`, `owner_id`, `embedding_model`, `model_version`,
  `lifecycle_state`), and each note carries its source `collection_id`. Import
  registers a collection from that row, never from its name, and keeps the
  label. The source `collection_id` is a key local to the bundle: the target
  mints or keeps its own id and never adopts the source's. A label already live
  on the target with another `content_type` or `owner_id` refuses that
  collection only (the report names both sides and counts its skipped notes,
  and the command exits 1 once it has printed everything); the same label with
  the same attributes maps to the existing row, so a re-import creates nothing.
  A row that is not `live` is skipped, counted and named, never registered
  live. A label with no row on the target is registered under the target's
  active embedding model (the notes are re-embedded from text) and the report
  names each collection whose model changed. A label of the minted form (`c`
  plus digits) is the source install's own, so it is not kept: the notes go to
  the label this install mints for the same attributes, and the report names the
  pair. A label that a rename left reserved (`label_reserved`) refuses that
  collection only. The bundle header carries `exported_by` (the client version
  and, when the engine reports one, its release); readers ignore it. `nx catalog
  import` reads the header before it connects, and a bundle newer than this
  client is refused with the `format_version` it holds and the newest this
  client reads ("Upgrade conexus, then import it again"), exit 1. A bundle of
  format 1 or 2 is refused the same way; see "Old recovery bundles" below.
- **No embeddings.** Import writes each note through the note writer
  (the one `store_put` uses), which re-embeds — the bundle is portable across embedding models. For an
  embedding-preserving per-collection backup use `nx store export COLLECTION`
  (`.nxexp`) — a different tool for a different job.
- **Fail-loud summary, never abort.** Unresolvable link endpoints and
  per-note outcomes are enumerated in the import report; the resolvable
  remainder still imports. Each note is written in one request together
  with its catalog owner rows, and lands in exactly one count: imported,
  failed (definitively not written), uncertain (the write may have
  landed), or written but not stamped complete. The command exits
  non-zero when any note did not verify; unresolvable links alone do
  not change the exit status.
- **Idempotent.** Re-importing the same bundle merges (the engine's
  duplicate-link `co_discovered_by` contract; store_put reconciles) —
  zero net growth on a second pass.
- **A note written as several pieces exports whole.** The note writer
  stores a long note as pieces under one catalog document (RDR-223); the
  export joins every piece in manifest position order into one record, and
  import hands the whole text to the note writer, which splits it again.
  A note with some pieces gone from T3, or whose manifest positions do not
  run 0 to n-1 (a lost leading or middle row; a lost final row is not
  detected), is left out of the bundle rather than exported short; the export
  names it (`have a piece missing from the store or a gap in their
  manifest`), the bundle header counts it (`notes_incomplete`), and the command
  exits 1 with the bundle written, so a scripted reinstall stops there. A note
  with every piece gone counts as a ghost, as does every note of a
  collection the engine no longer has registered. Any other store read
  error stops the export with a non-zero exit and no bundle, so an
  unreadable piece is never reported as a missing one. A keyless note takes its chunk-row keys from
  the first piece whose row is its own write.
- **Spans degrade gracefully.** A `chash:`-anchored link span whose
  chunk no longer exists on the target is stripped and counted in the
  import report; the link itself still imports.
- **A note's own `tags`, `category` and `ttl_days` are carried.** They
  come from the note's catalog entry (`meta`, see
  [storage-tiers](storage-tiers.md#a-notes-own-keys-in-the-catalog)),
  not from the T3 chunk row, so two notes with identical text each export
  their own. `ttl_days` is a positive integer or `null` (permanent); a
  recorded value that is not a positive integer imports as permanent. A
  note written before the catalog kept these keys, or stored with none of
  them before every put wrote `put_at` (nexus-6pfgb.15; an entry holding
  `put_at` answers for its note, so its unset keys export empty and are not
  counted), exports with all three empty: the export never reads a
  note's keys off a chunk row (RDR-236 Phase 4 Step 1, nexus-6pfgb.65),
  because the row is the last writer's, a departed co-owner's values stay
  on it, and a current client no longer writes a note's own facts to its
  rows. `nx catalog backfill-meta` fills the keys of such a note first,
  where it can attribute a row to it. The export summary counts a note
  whose row still held a value (`note keys not recovered`). Import restarts a note's TTL
  clock: the expiry is `ttl_days` from the import, not from the original
  store. Importing the same bundle again restarts it again. A note already
  past its expiry but not yet reaped is exported (expiry cannot be judged
  from the catalog) and comes back with a full TTL. Importing over an
  existing permanent note of the same title makes it expiring.

##### Old recovery bundles

A bundle of format 1 or 2 records each collection by name only, and a name no longer says what a collection is. From
conexus 8.26.0 `nx catalog import` refuses it with one message and exit 1, before it connects to anything or writes
anything (RDR-229 P4.4). Format 3 first shipped in conexus 8.5.6, so an install older than that writes the old format
again when it exports. Two ways to restore one:

1. **The install that wrote it still exists.** Upgrade it to conexus 8.5.6 or later, run `nx catalog export` there, and
   import the new file here.
2. **That install is gone.** conexus 8.25.x is the last release line that imports a format 1 or 2 bundle. Install it in a
   separate environment, with its own empty config directory and not over this `nx` (for example `uvx --from
   'conexus==8.25.*' nx ...`), import the bundle there, run `nx catalog export` again (it writes format 3), and import
   that file here.

A note in a format 3 bundle whose collection had no registry row at export carries `collection_id: null` and is still
restored by name, until a later release removes that path (from 8.26.0, and only once RDR-229 P4.1 Phase F makes every collection have a row).


```bash
nx catalog reconcile --dry-run    # preview manifest-gap repairs
nx catalog reconcile              # rebuild missing document_chunks rows
```

Repairs `document_chunks` manifest gaps left by a persistently-failed manifest-write hook (e.g. the catalog engine-service was briefly unreachable during indexing): a document with `chunk_count > 0` but fewer manifest rows than that (including zero). Such a document silently drops out of catalog-aware retrieval even though T3 still has its chunks. `reconcile` rebuilds a document with no manifest rows from the T3 chunks in its `physical_collection`, matched by `content_hash` and ordered by character/line span. A document that already has some rows is not written into and its `chunk_count` is not changed; it is marked for re-index (its index fence is set to `failed`), and it is re-indexed by re-indexing its source: the next `nx index repo` for a repo file, `nx index pdf` / `md` / `rdr` for a document indexed that way, `nx store put` again under the same collection and title for a note. The rebuild of a document with no rows sets its `chunk_count` to the number of rows rebuilt (the append folds it); if that is fewer than the count it had, it is marked the same way, and the failed fence, not a gap, is what makes the next index of its source rewrite it. `nx index repo` also prints an end-of-run `WARNING: catalog manifest write failed for N document(s)` pointing here when a write fails during that run (GH #1371).

### Bulk operations

```bash
nx catalog link-bulk-delete --type implements-heuristic --created-by index_hook --dry-run   # clears the legacy heuristic edges
```

Preview and bulk-delete links by type and/or creator. Always use `--dry-run` first.

For a single link pair, `nx catalog unlink <from> <to> --type <link_type>` removes it directly (both endpoints accept tumblers or titles; `--type` is required, there is no remove-all-types mode).

### Discovery and observability

```bash
nx catalog orphans --no-links           # entries with zero links
nx catalog coverage                     # % of entries with links, by content type
nx catalog coverage --owner 1.1         # scoped to a specific repo
nx catalog suggest-links --limit 20     # unlinked code-RDR pairs by name overlap
nx catalog links-for-file src/foo.py    # all docs linked to a file
nx catalog session-summary              # recently modified files + linked RDRs
```

Use `coverage` to track link graph completeness. Use `orphans` to find documents that need linking. `links-for-file` shows the design context for any source file.

### Link generation

```bash
nx catalog generate-links               # full batch scan — all linkers
nx catalog generate-links --dry-run     # preview without creating
```

Normal `nx index repo` runs generate links incrementally (only for newly indexed files). Use `generate-links` for the full O(n×m) batch scan after bulk imports or initial setup.

### Housekeeping

```bash
nx catalog gc                           # delete entries missed in 2+ index runs
nx catalog gc --dry-run                 # preview
```

The indexer automatically tracks `miss_count` for each catalog entry. Files deleted or renamed are detected: renames (same content hash at a new path) transfer links to the new entry; true deletions are evicted after 2 consecutive missed index runs, except that a complete `nx index repo` run from the owner's main checkout retires, in that run, a file git no longer tracks and that is gone from disk (GH #1610). `gc` provides the manual escape hatch.

### Ghost and dormant collections

```bash
nx catalog sweep-ghosts            # dry-run report
nx catalog sweep-ghosts --apply    # reclaim ghosts, mark dormant collections
nx catalog sweep-ghosts --json     # dry-run report as JSON
```

RDR-204's ghost sweep (7.58.0, nexus-29drn) runs automatically at most once
per tenant, the first authenticated request after a durable engine-side
marker is absent, then disarms itself for that tenant forever. A
collection that becomes a ghost afterward — a quarantine sibling that
finishes draining, a re-home whose source collection empties out — has
nothing to collect it until an operator runs this verb. It reuses the same
engine-side classification the automatic sweep uses (`POST
/v1/catalog/ghost-sweep`), and calling it never touches the automatic
sweep's one-shot marker, so the automatic trigger still fires at most once
regardless of how many times this runs.

Two dispositions, reported per row:

- **Ghosts** — collections nothing references any more (no live row in any
  non-audit collection-scoped table). `--apply` deletes the registry row.
  A rename's retired row whose successor is still registered is a live
  redirect and is left unchanged; one whose successor is gone is a ghost.
- **Dormant** — collections still referenced somewhere but with no vector
  stats row (nothing to embed or read). `--apply` flips `lifecycle_state`
  to `dormant`; the row itself is not deleted — see [Choosing and Naming Collections §
  Rule 6](collections.md#rule-6-lifecycle-goes-through-the-catalog)
  for the `lifecycle_state` filter (`live`, `quarantine`, `dormant`,
  `disputed`).

A quarantine row still referenced by something is held unconditionally
(never relitigated into dormant) — reported as a count only, no names.

`nx doctor` reports the same count as a `ghost-sweep` row, naming
`nx catalog sweep-ghosts --apply` as the remedy. Requires an engine at or
past the nexus-29drn release (`engine-service-v0.1.130`); an older engine
refuses `POST /v1/catalog/ghost-sweep` and the CLI names the required
release in its error.

### Path migration

```bash
nx doctor --fix-paths --dry-run         # preview absolute→relative migration
nx doctor --fix-paths                   # apply migration (catalog + T3 source_path)
```

After upgrading to RDR-060, run `--fix-paths` once to migrate existing absolute `file_path` entries to relative paths. Curator-owned entries (PDFs, standalone docs) are skipped — they keep absolute paths by design.

### Troubleshooting

**Catalog and T3 disagree** (a document's manifest references chunks T3 no longer has, or vice versa): there is no local cache to delete or rebuild — the catalog lives in the engine's Postgres and every read/write goes there directly (see [How it's stored](#how-its-stored)). Run `nx catalog verify` to reconcile against T3 on the chash identity (`--collection <name>` to scope to one physical collection, `--heal` for per-document repair prompts). For manifest gaps specifically (a document with more chunks than manifest rows), `nx catalog reconcile` rebuilds the rows of a document that has none from T3; a document that has some rows is marked for re-index instead (see the reconcile paragraph above).

**Catalog entries missing after data recovery:** Run `nx catalog backfill` to re-populate catalog entries from T3 metadata and registered repos.

**Links point to deleted documents:** Run `nx catalog link-audit` to find orphans. Decide whether to keep them (historical record) or delete with `link-bulk-delete`.

**Spans show wrong text after re-indexing:** Positional spans (`42-57`) become stale when file content changes, and `link-audit` does not check them: it reports stale `dchash:` spans only. Run `link-audit` to identify stale `dchash:` spans. Prefer `dchash:` spans for durable references (`nx catalog span` makes one).
