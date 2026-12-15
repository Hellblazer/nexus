// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import com.fasterxml.jackson.annotation.JsonInclude;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.DeserializationFeature;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.SerializationFeature;
import com.fasterxml.jackson.datatype.jsr310.JavaTimeModule;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpHandler;
import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.CollectionLabel;
import dev.nexus.service.db.GraphScopeFilter;
import dev.nexus.service.vectors.ChunkKeyAllowlistCheck;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.io.IOException;
import java.io.InputStream;
import java.util.*;

/**
 * RDR-152 bead nexus-gmiaf.18 — Catalog HTTP endpoints.
 *
 * <p>Mirrors the full surface of the Python catalog MCP tools:
 * catalog_register, catalog_show, catalog_list, catalog_search,
 * catalog_update, catalog_link, catalog_links, catalog_link_query,
 * catalog_resolve, catalog_stats, catalog_unlink, catalog_link_bulk.
 *
 * <p>Route table (all under {@code /v1/catalog/}):
 * <pre>
 *   POST  /v1/catalog/register           upsert owner + document
 *   GET   /v1/catalog/show               get document by tumbler (or title)
 *   GET   /v1/catalog/list               list documents (paginated)
 *   GET   /v1/catalog/descendants        all documents under a tumbler prefix (unbounded, T2 nexus/chroma-residue-plan-2026-08-10 §C1)
 *   GET   /v1/catalog/search             FTS search
 *   POST  /v1/catalog/update             update document fields
 *   POST  /v1/catalog/update_many        batch-update fields for N documents (nexus-xedhp)
 *   POST  /v1/catalog/merge              collapse a duplicate document into its canonical one, one transaction (nexus-z4rpi)
 *   POST  /v1/catalog/documents/move     re-point a curator document at a new path, absorbing the row registered there; dry_run required (RDR-254; CatalogMoveRoutes)
 *   POST  /v1/catalog/note_uri_repair    census (and, with apply, rewrite) of note rows whose source_uri names a collection the note no longer lives in (nexus-bivz3.24)
 *   POST  /v1/catalog/sensitivity        set or clear the one-way sensitive flag on N documents, audited (nexus-rfvyy.6.5, RDR-243)
 *   POST  /v1/catalog/delete_many        batch-tombstone N documents (nexus-xedhp)
 *   DELETE /v1/catalog/delete            delete document by tumbler
 *   POST  /v1/catalog/link               upsert link
 *   POST  /v1/catalog/unlink             delete link
 *   GET   /v1/catalog/links              links from/to tumbler (BFS optional)
 *   GET   /v1/catalog/link_query         paginated link query with filters
 *   GET   /v1/catalog/resolve            resolve doc by file_path / source_uri / title
 *   GET   /v1/catalog/by_title           every live doc whose title equals ?title= exactly, optional ?owner=&content_type=&chunk_count= (nexus-gacz0)
 *   GET   /v1/catalog/stats              per-tenant catalog statistics
 *   POST  /v1/catalog/traverse           BFS graph traversal
 *   POST  /v1/catalog/manifest/write     replace manifest
 *   POST  /v1/catalog/manifest/append    append chunks
 *   POST  /v1/catalog/manifest/write_many batch replace manifests for multiple docs (+chunk_count)
 *   GET   /v1/catalog/manifest/get       get manifest for doc_id
 *   POST  /v1/catalog/manifest/get_many  batch-fetch manifests for multiple doc_ids (nexus-7lm3q)
 *   POST  /v1/catalog/manifest/chashes_many batch-fetch just the chash list for multiple doc_ids (nexus-eslkl)
 *   POST  /v1/catalog/manifest/purge     purge manifest for doc_id
 *   GET   /v1/catalog/manifest/chashes   chashes for collection
 *   POST  /v1/catalog/manifest/resync    recompute chunk_count from manifest row count
 *   GET   /v1/catalog/manifest/fillable?kind=labels|spans&limit=N  strict bounded count of the manifest rows the two upgrade rungs would fill (nexus-f3yqd)
 *   POST  /v1/catalog/manifest/fill      fill exactly those rows as a background job: 202 {job_id, created} (nexus-f3yqd, R2)
 *   GET   /v1/catalog/manifest/fill/{job_id}  the fill job: state, stage, done_rows, total_rows, filled, cursor, counts (nexus-f3yqd, R2)
 *   GET   /v1/catalog/manifest/foreign_collection?limit=N  live documents whose manifest names chunks outside their physical_collection (GH #1611)
 *   GET   /v1/catalog/uri_segment_census?limit=N  chroma:// and nx-note:// source-URI rows grouped by table, scheme, segment and collection, with the collection's content type (RDR-229 P1.2)
 *   GET   /v1/catalog/rdr229_completion_counts  the caller's tenant's registry rows, live collections, dangling and self-id tombstones, and orphan/unstamped rows per NOT VALID table (RDR-229 P3.1; /v1/status carries none)
 *   GET   /v1/catalog/sensitive?limit=N  the tenant's live sensitive documents, listed up to N, with the total (nexus-f3yqd)
 *   GET   /v1/catalog/sensitive/locators?limit=N  the live sensitive documents and the live aliases of them, with the six locator fields, sensitive included (nexus-uwggq.2.5)
 *   GET   /v1/catalog/docs/by-scheme?scheme=S&limit=&offset=  live documents whose urlparse(source_uri).scheme is S lowercased, a page of at most 1000 with the exact count (nexus-uwggq.1.5)
 *   GET   /v1/catalog/docs/by-author?author=T&limit=&offset=  live documents whose author contains the text, case-insensitively, a page of at most 1000 with the exact count (nexus-uwggq.2.3)
 *   GET   /v1/catalog/docs/by-meta?content_type=&meta.K=V&meta_min.K=N&meta_default.K=T&limit=&offset=  live documents whose own metadata satisfies every clause, a page of at most 1000 with the exact count (nexus-uwggq.2.4)
 *   GET   /v1/catalog/stub-metadata?limit=N  per knowledge/docs collection, the PDF chunks still carrying the upload placeholder metadata, up to N (nexus-f3yqd)
 *   GET   /v1/catalog/index-run/census?limit=N  bounded census of stale index-run fences, unstamped documents and failed documents with ownerless chunks (nexus-f3yqd)
 *   GET   /v1/catalog/owners/next_seq_drift?limit=N  read-only list of the owners whose next_seq trails their highest child; the sweep below floors them (nexus-f3yqd)
 *   GET   /v1/catalog/manifest/section_label_fillable?limit=N  bounded count of legacy manifest rows the manifest-section-labels rung could still fill (nexus-l4hds)
 *   GET   /v1/catalog/manifest/null_collection  read-only count of pre-backfill (collection IS NULL) manifest rows (T2 nexus/chroma-residue-plan-2026-08-10 §C2)
 *   GET   /v1/catalog/chash/conformance   per-table chash width-conformance report (tenant-scoped, RDR-180 nexus-du2dw)
 *   GET   /v1/catalog/manifest/verify    per-doc referenced/present/missing (RUNFENCE, nexus-5xn3k.2)
 *   GET   /v1/catalog/manifest/verify_all per-collection referenced/present/missing, every live doc
 *   POST  /v1/catalog/index-run/begin    stamp index_state='indexing' (idempotent, NOT a lock)
 *   POST  /v1/catalog/index-run/begin-many batch index_state='indexing' for N docs, ONE round trip (nexus-vw594 F1)
 *   POST  /v1/catalog/index-run/complete FAIL-CLOSED verify-then-stamp index_state='complete'
 *   POST  /v1/catalog/index-run/fail     stamp index_state='failed'
 *   POST  /v1/catalog/resolve_many       batch-resolve multiple doc_ids to entries (nexus-7lm3q)
 *   POST  /v1/catalog/list_by_file_paths batch owner-agnostic file_path lookup, N paths -> live docs (nexus-1vc0n)
 *   POST  /v1/catalog/owners/upsert      upsert owner
 *   GET   /v1/catalog/owners/list        list all owners
 *   POST  /v1/catalog/owners/sweep_next_seq_drift  floor every drifted owner's next_seq (nexus-0ehwe item 5)
 *   POST  /v1/catalog/owners/deactivate  soft-delete an owner (nexus-cw262 -- excluded from list/by_type by default)
 *   POST  /v1/catalog/owners/move        keep a repo owner across a root move: fold the owner at the new root, rewrite its URIs; dry_run required (RDR-254; CatalogMoveRoutes)
 *   POST  /v1/catalog/owners/reactivate  clear an owner's deactivated_at (nexus-cw262)
 *   GET   /v1/catalog/owners/by_repo     get owner by repo_hash
 *   POST  /v1/catalog/collections/upsert upsert collection
 *   GET   /v1/catalog/collections/list   list collections (rows carry collection_id, RDR-229 P3.5a, read-only)
 *   GET   /v1/catalog/collections/get    get collection by name (row carries collection_id; so does /collections/for_tuple)
 *   POST  /v1/catalog/collections/supersede supersede collection
 *   POST  /v1/catalog/collections/rename rename collection (cascade)
 *   POST  /v1/catalog/collections/rehome re-home a collection onto a live target (one txn)
 *   POST  /v1/catalog/collections/rehome/status what still names the source (pollable)
 *   POST  /v1/catalog/collections/delete delete collection + cascade all in-PG lifecycle state (RDR-164 P2)
 *   GET   /v1/catalog/coverage            link coverage by content type (nexus-3cwnx)
 *   POST  /v1/catalog/import/owner       ETL import owner
 *   POST  /v1/catalog/import/document    ETL import document
 *   POST  /v1/catalog/import/link        ETL import link
 *   POST  /v1/catalog/import/chunk       ETL import chunk
 *   POST  /v1/catalog/import/collection  ETL import collection
 *   POST  /v1/catalog/doc/resolve_or_register  resolve a document by (owner, source_uri) or register it (RDR-193, nexus-u5m5g.3)
 *   POST  /v1/catalog/links/upsert_many  batch link upsert (RDR-193, nexus-u5m5g.4; CatalogLinksHandler)
 *   POST  /v1/catalog/links/same_content same-as linker (RDR-193, nexus-u5m5g.4; CatalogLinksHandler)
 *   POST  /v1/catalog/reconcile/stage    stage one page (at most 1000) of a reconcile run's landing rows (RDR-193)
 *   POST  /v1/catalog/reconcile/commit   commit a staged run as a background job: 202 {job_id}, 409 / 503 (RDR-193)
 *   GET   /v1/catalog/reconcile/{job_id} the commit job: running, succeeded with the outcome, or failed with the error (RDR-193)
 * </pre>
 *
 * <p>All endpoints require {@code Authorization: Bearer <token>} (enforced by
 * {@link AuthFilter}) and {@code X-Nexus-Tenant} header.
 *
 * <p>All request/response bodies are JSON. Errors return
 * {@code {"error":"<message>"}} with appropriate HTTP status.
 */
public final class CatalogHandler implements HttpHandler {

    private static final Logger log = LoggerFactory.getLogger(CatalogHandler.class);

    static final ObjectMapper MAPPER = new ObjectMapper()
            .registerModule(new JavaTimeModule())
            .disable(SerializationFeature.WRITE_DATES_AS_TIMESTAMPS)
            .configure(DeserializationFeature.FAIL_ON_UNKNOWN_PROPERTIES, false)
            .setSerializationInclusion(JsonInclude.Include.ALWAYS);

    private static final TypeReference<Map<String, Object>> MAP_TYPE = new TypeReference<>() {};

    /**
     * Upper bound on doc_ids accepted by the batch endpoints
     * ({@code /manifest/get_many}, {@code /resolve_many}). Well under
     * PostgreSQL's 32767-parameter Bind-message hard limit. nexus-7lm3q review. Package-private: {@code CatalogLinksHandler}
     * (the batch link routes) takes the same bound from here.
     */
    static final int MAX_BATCH_DOC_IDS = 1000;

    private final CatalogRepository repo;
    private final dev.nexus.service.db.CombinedWriteService combinedWriteService;
    /** RDR-193 Part C (nexus-u5m5g.3): the reconcile commit jobs; null answers the commit and poll routes 503. */
    private final EngineJobs<Void> reconcileJobs;
    /** RDR-236 Step 2a (nexus-6pfgb.66): the log-mode chunk-metadata allow-list the three combined routes ask. */
    private final ChunkKeyAllowlistCheck chunkKeyCheck;
    /** RDR-193 Part A4 (nexus-u5m5g.4): the link batch routes and the combined list read. */
    private final CatalogLinksHandler linkRoutes;
    /** nexus-f3yqd: the bounded read routes of engine 0.1.188 (the sensitive list, the strict fillable count). */
    private final CatalogBoundedReadRoutes boundedReads;
    /** nexus-f3yqd: {@code GET /stub-metadata}, the doctor's PDF placeholder-metadata read. */
    private final CatalogStubMetadataRoute stubMetadataRoute;
    /** nexus-f3yqd: the two census routes of engine 0.1.190 (the index-run census, the read-only next_seq drift). */
    private final CatalogCensusRoutes censusRoutes;
    /** RDR-254 P1-S2: the owner route bodies moved out of this class. */
    private final CatalogOwnerRoutes ownerRoutes;
    /** RDR-254: the document and owner move routes. */
    private final CatalogMoveRoutes moveRoutes;
    /** nexus-f3yqd R2: the manifest fill job routes ({@link CatalogManifestFillRoutes}). */
    private final CatalogManifestFillRoutes manifestFill;
    /** The statement timeout a reconcile commit runs under: the reconcile instance's maximum runtime, never more. */
    private final java.time.Duration reconcileStatementTimeout;
    /** RDR-134 Step 2 (nexus-7fku2.1.2): drops the cached topic coverage of what a write to the routes below changed. */
    private final CoverageInvalidation coverage;
    /** The routes that change which chunks are live, answered in the request (the two 202 jobs, reconcile commit and manifest fill, drop in their own bodies). */
    static final java.util.Set<String> COVERAGE_OPS = java.util.Set.of(
        "/register", "/doc/register_many", "/update", "/update_many", "/merge", "/delete", "/delete_many", "/restore",
        "/purge-trash", "/ghost-sweep", "/manifest/write", "/manifest/append", "/manifest/append_many",
        "/manifest/write_many", "/manifest/purge", "/manifest/resync", "/manifest/null_collection",
        "/collections/delete", "/collections/rename", "/collections/rehome", "/collections/supersede",
        "/import/document", "/import/chunk", "/import/collection", "/documents/move", "/owners/move");

    /**
     * The statement timeout production runs a reconcile commit under: the reconcile registry's per-job cap, because
     * that cap interrupts nothing inside the database (the job only asks {@code stopReason()} before its statement),
     * so the database must stop a stuck statement at the same bound.
     */
    static final java.time.Duration RECONCILE_STATEMENT_TIMEOUT = EngineJobs.RECONCILE.maxRuntime();

    public CatalogHandler(CatalogRepository repo) {
        this(repo, null);
    }

    /**
     * nexus-kl2z6 increment 1: {@code combinedWriteService} may be null — a
     * request carrying {@code chunks} then answers 503 (matches {@link
     * VectorHandler}'s absent-backend pattern: refuse explicitly, never
     * NPE). Every EXISTING call site keeps the 1-arg constructor and gets
     * byte-for-byte the pre-kl2z6 behaviour.
     */
    public CatalogHandler(CatalogRepository repo,
                           dev.nexus.service.db.CombinedWriteService combinedWriteService) {
        this(repo, combinedWriteService, null);
    }

    /**
     * RDR-193 Part C (nexus-u5m5g.3): {@code reconcileJobs} is the registry the reconcile commit runs its jobs on
     * ({@code NexusService} passes its tenant-evicted instance); null answers the commit and poll routes 503.
     */
    public CatalogHandler(CatalogRepository repo,
                           dev.nexus.service.db.CombinedWriteService combinedWriteService,
                           EngineJobs<Void> reconcileJobs) {
        this(repo, combinedWriteService, reconcileJobs, RECONCILE_STATEMENT_TIMEOUT);
    }

    /**
     * As above with the commit's statement timeout given (a test shortens it; it never exceeds the job cap in
     * service). {@code statement_timeout} is a 32-bit count of milliseconds, so a timeout that is not positive or does
     * not fit is refused here, not on the first commit.
     */
    CatalogHandler(CatalogRepository repo,
                   dev.nexus.service.db.CombinedWriteService combinedWriteService,
                   EngineJobs<Void> reconcileJobs, java.time.Duration reconcileStatementTimeout) {
        this(repo, combinedWriteService, reconcileJobs, reconcileStatementTimeout, new ChunkKeyAllowlistCheck());
    }

    /**
     * Production wiring plus the chunk-metadata allow-list check (RDR-236 Phase 4 Step 2a, nexus-6pfgb.66): {@code
     * NexusService} passes the one instance it also hands the vector handler and evicts per tenant.
     */
    public CatalogHandler(CatalogRepository repo,
                          dev.nexus.service.db.CombinedWriteService combinedWriteService,
                          EngineJobs<Void> reconcileJobs, ChunkKeyAllowlistCheck chunkKeyCheck) {
        this(repo, combinedWriteService, reconcileJobs, RECONCILE_STATEMENT_TIMEOUT, chunkKeyCheck);
    }

    CatalogHandler(CatalogRepository repo,
                   dev.nexus.service.db.CombinedWriteService combinedWriteService,
                   EngineJobs<Void> reconcileJobs, java.time.Duration reconcileStatementTimeout,
                   ChunkKeyAllowlistCheck chunkKeyCheck) {
        this(repo, combinedWriteService, reconcileJobs, reconcileStatementTimeout, chunkKeyCheck, null);
    }

    /**
     * Production wiring of the manifest fill jobs (nexus-f3yqd, R2): {@code manifestFillJobs} is the registry the
     * fill runs on ({@code NexusService} passes its tenant-evicted instance); null answers the fill routes 503.
     */
    public CatalogHandler(CatalogRepository repo,
                          dev.nexus.service.db.CombinedWriteService combinedWriteService,
                          EngineJobs<Void> reconcileJobs, ChunkKeyAllowlistCheck chunkKeyCheck,
                          EngineJobs<ManifestFillJobs.Progress> manifestFillJobs) {
        this(repo, combinedWriteService, reconcileJobs, RECONCILE_STATEMENT_TIMEOUT, chunkKeyCheck, manifestFillJobs);
    }

    CatalogHandler(CatalogRepository repo,
                   dev.nexus.service.db.CombinedWriteService combinedWriteService,
                   EngineJobs<Void> reconcileJobs, java.time.Duration reconcileStatementTimeout,
                   ChunkKeyAllowlistCheck chunkKeyCheck, EngineJobs<ManifestFillJobs.Progress> manifestFillJobs) {
        this(repo, combinedWriteService, reconcileJobs, reconcileStatementTimeout, chunkKeyCheck, manifestFillJobs, null);
    }

    /** Full wiring plus the topic-coverage cache NexusService also hands the vector and taxonomy handlers (RDR-134 Step 2). */
    public CatalogHandler(CatalogRepository repo,
                          dev.nexus.service.db.CombinedWriteService combinedWriteService,
                          EngineJobs<Void> reconcileJobs, ChunkKeyAllowlistCheck chunkKeyCheck,
                          EngineJobs<ManifestFillJobs.Progress> manifestFillJobs,
                          dev.nexus.service.db.TaxonomyCoverage taxonomyCoverage) {
        this(repo, combinedWriteService, reconcileJobs, RECONCILE_STATEMENT_TIMEOUT, chunkKeyCheck, manifestFillJobs,
            taxonomyCoverage);
    }

    CatalogHandler(CatalogRepository repo,
                   dev.nexus.service.db.CombinedWriteService combinedWriteService,
                   EngineJobs<Void> reconcileJobs, java.time.Duration reconcileStatementTimeout,
                   ChunkKeyAllowlistCheck chunkKeyCheck, EngineJobs<ManifestFillJobs.Progress> manifestFillJobs,
                   dev.nexus.service.db.TaxonomyCoverage taxonomyCoverage) {
        this.coverage = new CoverageInvalidation(taxonomyCoverage, COVERAGE_OPS);
        if (reconcileStatementTimeout == null || reconcileStatementTimeout.isZero() || reconcileStatementTimeout.isNegative()
                || reconcileStatementTimeout.compareTo(java.time.Duration.ofMillis(Integer.MAX_VALUE)) > 0) {
            throw new IllegalArgumentException("the reconcile statement timeout must be positive and at most "
                + Integer.MAX_VALUE + " ms (the range of statement_timeout), got " + reconcileStatementTimeout);
        }
        this.chunkKeyCheck = java.util.Objects.requireNonNull(chunkKeyCheck, "chunkKeyCheck");
        this.repo = repo;
        this.linkRoutes = new CatalogLinksHandler(new dev.nexus.service.db.CatalogLinksRepository(repo));
        this.boundedReads = new CatalogBoundedReadRoutes(repo);
        this.stubMetadataRoute = new CatalogStubMetadataRoute(new dev.nexus.service.db.PdfStubMetadataReads(repo, repo.gate3()));
        this.ownerRoutes = new CatalogOwnerRoutes(repo);
        this.moveRoutes = new CatalogMoveRoutes(new dev.nexus.service.db.CatalogMoves(repo));
        this.censusRoutes = new CatalogCensusRoutes(
            new dev.nexus.service.db.IndexRunCensusReads(repo, repo.gate3()), new dev.nexus.service.db.NextSeqDriftReads(repo));
        this.manifestFill = new CatalogManifestFillRoutes(new dev.nexus.service.db.ManifestFill(repo),
            new dev.nexus.service.db.ManifestFillableCount(repo), manifestFillJobs, coverage);
        this.combinedWriteService = combinedWriteService;
        this.reconcileJobs = reconcileJobs;
        this.reconcileStatementTimeout = reconcileStatementTimeout;
    }

    /** The statement timeout this handler's reconcile commit runs under. */
    java.time.Duration reconcileStatementTimeout() {
        return reconcileStatementTimeout;
    }

    @Override
    public void handle(HttpExchange exchange) throws IOException {
        String tenant = RequestContext.tenant();
        if (tenant == null) {
            HttpUtil.send(exchange, 500, "{\"error\":\"internal: tenant not set\"}");
            return;
        }

        String path   = exchange.getRequestURI().getPath();
        String op     = path.replaceFirst("^/v1/catalog", "");
        String method = exchange.getRequestMethod().toUpperCase(Locale.ROOT);
        final boolean armed = coverage.arm(exchange, op, tenant);

        try {
            switch (op) {
                // ── Documents ─────────────────────────────────────────────────
                case "/register"              -> handleRegister(exchange, tenant, method);
                case "/show"                  -> handleShow(exchange, tenant, method);
                case "/list"                  -> handleList(exchange, tenant, method);
                case "/descendants"           -> handleDescendants(exchange, tenant, method);
                case "/search"                -> handleSearch(exchange, tenant, method);
                case "/update"                -> handleUpdate(exchange, tenant, method);
                case "/update_many"           -> handleUpdateMany(exchange, tenant, method);
                case "/merge"                 -> handleMerge(exchange, tenant, method);
                case "/documents/move"        -> handleDocumentsMove(exchange, tenant, method);
                case "/note_uri_repair"       -> handleNoteUriRepair(exchange, tenant, method);
                case "/sensitivity"           -> handleSensitivity(exchange, tenant, method);
                case "/delete"                -> handleDelete(exchange, tenant, method);
                case "/delete_many"           -> handleDeleteMany(exchange, tenant, method);
                case "/restore"               -> handleRestore(exchange, tenant, method);
                case "/trash"                 -> handleTrash(exchange, tenant, method);
                case "/purge-trash"           -> handlePurgeTrash(exchange, tenant, method);
                case "/ghost-sweep"           -> handleGhostSweep(exchange, tenant, method);
                case "/resolve"               -> handleResolve(exchange, tenant, method);
                case "/by_title"              -> handleByTitle(exchange, tenant, method);
                case "/stats"                 -> handleStats(exchange, tenant, method);

                // ── Links ─────────────────────────────────────────────────────
                case "/link"                  -> handleLink(exchange, tenant, method);
                case "/unlink"                -> handleUnlink(exchange, tenant, method);
                case "/links"                 -> handleLinks(exchange, tenant, method);
                case "/link_query"            -> handleLinkQuery(exchange, tenant, method);
                case "/traverse"              -> handleTraverse(exchange, tenant, method);

                // ── Manifest ──────────────────────────────────────────────────
                case "/manifest/write"        -> handleManifestWrite(exchange, tenant, method);
                case "/manifest/append"       -> handleManifestAppend(exchange, tenant, method);
                case "/manifest/append_many"  -> handleManifestAppendMany(exchange, tenant, method);
                case "/manifest/write_many"   -> handleManifestWriteMany(exchange, tenant, method);
                case "/manifest/get"          -> handleManifestGet(exchange, tenant, method);
                case "/manifest/get_many"     -> handleManifestGetMany(exchange, tenant, method);
                case "/manifest/chashes_many" -> handleManifestChashesMany(exchange, tenant, method);
                case "/manifest/purge"        -> handleManifestPurge(exchange, tenant, method);
                case "/manifest/chashes"      -> handleManifestChashes(exchange, tenant, method);
                case "/manifest/docs_for_chashes" -> handleDocsForChashes(exchange, tenant, method);
                case "/manifest/chash_positions" -> handleChashPositions(exchange, tenant, method);
                case "/manifest/resync"       -> handleManifestResync(exchange, tenant, method);
                case "/manifest/null_collection" -> handleManifestNullCollection(exchange, tenant, method);
                case "/manifest/section_label_fillable" -> handleManifestSectionLabelFillable(exchange, tenant, method);
                case "/manifest/fillable"     -> handleManifestFillable(exchange, tenant, method);
                case "/manifest/fill"         -> handleManifestFill(exchange, tenant, method);
                case "/sensitive"             -> handleSensitiveList(exchange, tenant, method);
                case "/sensitive/locators"    -> handleSensitiveLocators(exchange, tenant, method);
                case "/docs/by-scheme"        -> handleDocsByScheme(exchange, tenant, method);
                case "/docs/by-author"        -> handleDocsByAuthor(exchange, tenant, method);
                case "/docs/by-meta"          -> handleDocsByMeta(exchange, tenant, method);
                case "/stub-metadata"         -> handleStubMetadata(exchange, tenant, method);
                case "/manifest/foreign_collection" -> handleManifestForeignCollection(exchange, tenant, method);
                case "/uri_segment_census"    -> handleUriSegmentCensus(exchange, tenant, method);
                case "/rdr229_completion_counts" -> boundedReads.rdr229CompletionCounts(exchange, tenant, method);   // RDR-229 P3.1 review N2: the caller's own counts
                case "/chash/conformance"     -> handleChashConformance(exchange, tenant, method);
                // nexus-ysrwi: the third sibling. /docs/orphaned already
                // existed; links had no equivalent, which is why the client
                // could not build a doctor check. (/manifest/orphans, its
                // other named sibling, was retired RDR-191 Phase 6,
                // nexus-o8dil.33 — the manifest-chunk FK makes the dangling
                // state it detected unreachable.)
                case "/links/orphaned"        -> handleLinksOrphaned(exchange, tenant, method);

                // ── Index run fence (RUNFENCE, nexus-5xn3k.2) ─────────────────
                // RDR-191 Phase 6 (nexus-o8dil.33): the READ-ONLY diagnostic
                // routes /manifest/verify and /manifest/verify_all are
                // retired — the manifest-chunk FK (catalog-029) makes the
                // dangling state they detected unreachable. The underlying
                // nexus.manifest_verify(text) SQL function and its
                // manifestVerifyCtx call site are NOT removed:
                // completeIndexRun below still depends on them for the
                // write-path fail-closed verify-then-stamp (a DIFFERENT
                // completeness question the FK does not answer).
                case "/index-run/begin"       -> handleIndexRunBegin(exchange, tenant, method);
                case "/index-run/begin-many"  -> handleIndexRunBeginMany(exchange, tenant, method);
                case "/index-run/complete"    -> handleIndexRunComplete(exchange, tenant, method);
                case "/index-run/fail"        -> handleIndexRunFail(exchange, tenant, method);
                case "/index-run/census"      -> handleIndexRunCensus(exchange, tenant, method);

                // ── Owners ────────────────────────────────────────────────────
                case "/owners/upsert"         -> handleOwnerUpsert(exchange, tenant, method);
                case "/owners/list"           -> handleOwnerList(exchange, tenant, method);
                case "/owners/sweep_next_seq_drift" -> handleOwnersSweepNextSeqDrift(exchange, tenant, method);
                case "/owners/next_seq_drift" -> handleNextSeqDriftRead(exchange, tenant, method);
                case "/owners/by_repo"        -> handleOwnerByRepo(exchange, tenant, method);
                case "/owners/by_name"        -> handleOwnerByName(exchange, tenant, method);
                case "/owners/head_hash"      -> handleOwnerHeadHash(exchange, tenant, method);
                case "/owners/show"           -> handleOwnerShow(exchange, tenant, method);
                case "/owners/by_type"        -> handleOwnerByType(exchange, tenant, method);
                case "/owners/deactivate"     -> handleOwnerDeactivate(exchange, tenant, method);
                case "/owners/reactivate"     -> handleOwnerReactivate(exchange, tenant, method);
                case "/owners/move"           -> handleOwnersMove(exchange, tenant, method);

                // ── Collections ───────────────────────────────────────────────
                case "/collections/upsert"    -> handleCollectionUpsert(exchange, tenant, method);
                case "/collections/list"      -> handleCollectionList(exchange, tenant, method);
                case "/collections/get"       -> handleCollectionGet(exchange, tenant, method);
                case "/collections/set_aspects_enabled" -> handleCollectionSetAspectsEnabled(exchange, tenant, method);
                case "/collections/supersede" -> handleCollectionSupersede(exchange, tenant, method);
                case "/collections/rename"    -> handleCollectionRename(exchange, tenant, method);
                case "/collections/rehome"    -> handleCollectionRehome(exchange, tenant, method);
                case "/collections/rehome/status" -> handleCollectionRehomeStatus(exchange, tenant, method);
                case "/collections/delete"    -> handleCollectionDelete(exchange, tenant, method);
                case "/collections/for_tuple" -> handleCollectionForTuple(exchange, tenant, method);
                case "/collections/health"    -> handleCollectionHealth(exchange, tenant, method);

                // ── Embedding profile (RDR-204 Phase 2, nexus-ft04v.33) ──────
                case "/embedding_profile"     -> handleEmbeddingProfile(exchange, tenant, method);

                // ── ETL imports ───────────────────────────────────────────────
                case "/import/owner"          -> handleImportOwner(exchange, tenant, method);
                case "/import/document"       -> handleImportDocument(exchange, tenant, method);
                case "/import/link"           -> handleImportLink(exchange, tenant, method);
                case "/import/chunk"          -> handleImportChunk(exchange, tenant, method);
                case "/import/collection"     -> handleImportCollection(exchange, tenant, method);

                // ── Coverage analytics (nexus-3cwnx) ──────────────────────────
                case "/coverage"                  -> handleCoverage(exchange, tenant, method);

                // ── Analytics queries (nexus-xnz0o CLI port helpers) ─────────
                case "/docs/distinct-collections" -> handleDocsDistinctCollections(exchange, tenant, method);
                case "/docs/collection-counts"    -> handleDocsCollectionCounts(exchange, tenant, method);
                case "/docs/collection-counts-all" -> handleDocsCollectionCountsAll(exchange, tenant, method);
                case "/docs/orphaned"             -> handleDocsOrphaned(exchange, tenant, method);
                case "/docs/absolute-paths"       -> handleDocsAbsolutePaths(exchange, tenant, method);
                case "/owners/all-with-roots"     -> handleOwnersWithRoots(exchange, tenant, method);
                case "/collections/owner-root"    -> handleCollectionOwnerRoot(exchange, tenant, method);

                // ── Scoring hot-path batch endpoints (nexus-qnp5s) ───────────
                case "/docs/chunk-counts"     -> handleDocChunkCounts(exchange, tenant, method);
                case "/links/from-batch"      -> handleLinksFromBatch(exchange, tenant, method);
                case "/links/upsert_many"     -> handleLinksUpsertMany(exchange, tenant, method);
                case "/links/same_content"    -> handleLinksSameContent(exchange, tenant, method);

                // ── Batch resolve endpoints (nexus-7lm3q) ────────────────────
                case "/resolve_many"          -> handleResolveMany(exchange, tenant, method);
                case "/list_by_file_paths"    -> handleListByFilePaths(exchange, tenant, method);

                // ── Span / chash resolution (nexus-njrcn.4) ──────────────────
                case "/resolve_span"          -> handleResolveSpan(exchange, tenant, method);
                case "/resolve_chash"         -> handleResolveChash(exchange, tenant, method);
                case "/resolve_chunk"         -> handleResolveChunk(exchange, tenant, method);

                // ── Server-side tumbler assignment ────────────────────────────
                case "/doc/register"          -> handleDocRegister(exchange, tenant, method);
                case "/doc/register_many"     -> handleRegisterMany(exchange, tenant, method);
                case "/doc/resolve_or_register" -> handleResolveOrRegister(exchange, tenant, method);

                // ── Reconcile (RDR-193 Part C, nexus-u5m5g.3) ─────────────────
                // The poll, GET /reconcile/{job_id}, carries its id in the path: it is the default branch below.
                case "/reconcile/stage"       -> handleReconcileStage(exchange, tenant, method);
                case "/reconcile/commit"      -> handleReconcileCommit(exchange, tenant, method);

                // ── Migration count verification (RDR-159 P-1a) ───────────────
                // ── GC audit (nexus-jqvzk) ────────────────────────────────────
                case "/gc_audit/record"       -> handleGcAuditRecord(exchange, tenant, method);
                case "/gc_audit/list"         -> handleGcAuditList(exchange, tenant, method);

                case "/verify/relation-counts" -> handleRelationCounts(exchange, tenant, method);

                default -> {
                    if (op.startsWith(RECONCILE_POLL_PREFIX)) {
                        handleReconcilePoll(exchange, tenant, method, op.substring(RECONCILE_POLL_PREFIX.length()));
                    } else if (op.startsWith(CatalogManifestFillRoutes.POLL_PREFIX)) {
                        manifestFill.poll(exchange, tenant, method, op.substring(CatalogManifestFillRoutes.POLL_PREFIX.length()));
                    } else {
                        HttpUtil.send(exchange, 404, "{\"error\":\"not found: " + op + "\"}");
                    }
                }
            }
        } catch (IllegalArgumentException e) {
            HttpUtil.send(exchange, 400, "{\"error\":" + MAPPER.writeValueAsString(e.getMessage()) + "}");
        } catch (CatalogRepository.CollectionMergeRefused e) {
            // nexus-v6za0: the rename txn's own emptiness assertion. Reachable only when a
            // concurrent write populates the target between the handler's pre-check and the
            // transaction — the TOCTOU case that assertion exists for. It is a REFUSAL, so it
            // gets the same 409 the pre-check gives, with the message that names the remedy.
            // It fell into the generic catch below for one commit and surfaced as an opaque 500.
            HttpUtil.send(exchange, 409, "{\"error\":" + MAPPER.writeValueAsString(e.getMessage()) + "}");
        } catch (CatalogRepository.CollectionHeldByReembedJob e) {
            // RDR-210 Phase 6 Step 2 (nexus-f98bg, ruling 4): the rename names a collection a re-embed job is
            // moving documents out of or into. A refusal naming the job, with its id for the client.
            Map<String, Object> body = new LinkedHashMap<>();
            body.put("error", e.getMessage());
            body.put("job_id", e.jobId().toString());
            HttpUtil.send(exchange, 409, MAPPER.writeValueAsString(body));
        } catch (CatalogRepository.SourceUriCollision e) {
            // nexus-sis0m.3, RDR-231: a move's source_uri rewrite (rename, re-home, /update and
            // /update_many collection moves) would land on a URI a live document already holds;
            // a refusal, not a server error. The message names the operation and the holder.
            HttpUtil.send(exchange, 409, "{\"error\":" + MAPPER.writeValueAsString(e.getMessage()) + "}");
        } catch (CatalogRepository.RehomeRefused e) {
            // nexus-wsx4l: the bounded re-home refused — same endpoints, an absent or
            // retired registry row, a non-positive bound, or shared-chash closure
            // reaching an already-torn document. All are REFUSALS with the reason in
            // the message, so they get the 409 CollectionMergeRefused gets above, not
            // the generic 500 that would discard the only text naming the remedy.
            HttpUtil.send(exchange, 409, "{\"error\":" + MAPPER.writeValueAsString(e.getMessage()) + "}");
        } catch (CatalogRepository.MergeRefused e) {
            // nexus-z4rpi: POST /merge refused — self-merge, not found/cross-tenant,
            // an already-aliased duplicate pointing elsewhere, or a would-be alias
            // cycle. Same 409-with-message shape as the other typed refusals above.
            HttpUtil.send(exchange, 409, "{\"error\":" + MAPPER.writeValueAsString(e.getMessage()) + "}");
        } catch (CatalogRepository.TombstonedDocumentException e) {
            // nexus-eldyi: a manifest write (write/append/purge) refused a
            // tombstoned target — the non-resurrection rule extended beyond
            // /update. Same 409 shape as CollectionMergeRefused above: a
            // refusal, not a server error.
            HttpUtil.send(exchange, 409, "{\"error\":" + MAPPER.writeValueAsString(e.getMessage()) + "}");
        } catch (dev.nexus.service.db.MintedLabel.SequenceBehindDataException
                 | dev.nexus.service.db.MintedLabel.LabelsTakenException
                 | dev.nexus.service.db.CollectionMint.LiveTupleConflict e) {
            // RDR-229 P3.8: a refusal of the collection mint or of a registering row that would hold a live tuple
            // another collection holds. The message names the collections or the remedy; nothing was written.
            HttpUtil.send(exchange, 409, "{\"error\":" + MAPPER.writeValueAsString(e.getMessage()) + "}");
        } catch (CatalogRepository.EmbeddingProfileConflictException e) {
            // RDR-204 Phase 1 (bead nexus-ft04v.8): the request is
            // well-formed, but this install's collection authority (the
            // profile, or an existing row's own model) says otherwise. 422,
            // not 400/409 — mirrors vectors.EmbeddingModelUnavailableException's
            // "well-formed but unprocessable in this configuration" contract.
            // The message names the authoritative value; tests assert its
            // content, not just the status.
            // RDR-229 P3.1 (nexus-p2m1x.17): a typed reason beside the message when the refusal carries one.
            HttpUtil.send(exchange, 422, MAPPER.writeValueAsString(e.reason() == null
                ? java.util.Map.of("error", e.getMessage())
                : java.util.Map.of("error", e.getMessage(), "reason", e.reason())));
        } catch (CatalogRepository.DocumentNotFoundException e) {
            // nexus-s13u0/RDR-191 GATE-2 review High: a manifest write
            // (write/append/import_chunks_batch) against a doc_id with no
            // catalog_documents row at all — the explicit-throw replacement
            // for the fk-001 FK violation this same shape used to surface as
            // before catalog_document_chunks.collection went NOT NULL (see
            // CatalogRepository.DocumentNotFoundException's own javadoc for
            // the caller-supplied collection contract). DocumentNotFoundException
            // extends IllegalStateException, NOT IllegalArgumentException, so
            // without this arm it fell into the generic catch below and
            // surfaced as an opaque 500 with the message dropped — the exact
            // mistake the CollectionMergeRefused arm above was already fixed
            // for once. 409, not 404: pre-fix this same case was an
            // SQLException class-23 FK violation, which the typed ladder
            // already maps to 409 via HttpUtil.sendTypedDbError — this keeps
            // the wire contract byte-identical rather than introducing an
            // unrequested 404.
            HttpUtil.send(exchange, 409, "{\"error\":" + MAPPER.writeValueAsString(e.getMessage()) + "}");
        } catch (CatalogRepository.IndexRunVerifyRefused e) {
            // nexus-5xn3k.2: /complete's fail-closed gate (memo §3.3, HARD spec
            // amendment T2 21350) — missing>0 OR referenced!=claimed chunk_count.
            // 409 carrying the counts so the client can log/retry rather than a
            // bare message string.
            Map<String, Object> body = new LinkedHashMap<>();
            body.put("error", e.getMessage());
            body.put("doc_id", e.docId);
            body.put("referenced", e.referenced);
            body.put("present", e.present);
            body.put("missing", e.missing);
            body.put("chunk_count", e.chunkCount);
            HttpUtil.send(exchange, 409, MAPPER.writeValueAsString(body));
        } catch (dev.nexus.service.vectors.UpstreamRateLimitedException e) {
            // nexus-99r7y: the combined write's server-side embed
            // (write_many -> CombinedWriteService -> CceEmbedder) hit
            // sustained Voyage 429s past the bounded budget. This WAS the
            // 2026-08-15 incident's exact surface: the old fixed retries
            // burned inside the edge's 30s bound and this ladder's generic
            // arm turned throttling into opaque 5xx while the engine was
            // idle. Mirror VectorHandler's arm: honest 429 + Retry-After.
            log.warn("event=catalog_upstream_rate_limited op={} tenant={} retry_after_s={} error={}",
                     op, tenant, e.retryAfterSeconds(), e.getMessage());
            exchange.getResponseHeaders().set("Retry-After", Long.toString(e.retryAfterSeconds()));
            HttpUtil.send(exchange, 429, "{\"error\":" + MAPPER.writeValueAsString(e.getMessage())
                + ",\"retry_after_seconds\":" + e.retryAfterSeconds() + "}");
        } catch (dev.nexus.service.vectors.RequestDeadlineExceededException e) {
            // nexus-qajw7: the combined write embeds through the same embedders
            // as /v1/vectors, so its deadline refusal or abort takes the same
            // 503 + Retry-After + outcome shape. It fell to the generic arm below
            // as an opaque 500 that the client never retried.
            log.warn("event=catalog_request_deadline_exceeded op={} tenant={} outcome={} retry_after_s={} error={}",
                     op, tenant, e.outcome().wire(), e.retryAfterSeconds(), e.getMessage());
            HttpUtil.sendRequestDeadlineExceeded(exchange, e);
        } catch (dev.nexus.service.vectors.OrtInitGate.ShutdownInProgressException e) {
            // nexus-o5xyx.3: write_many's server-side embed was refused or cancelled
            // because the engine is exiting. No chunk rows were inserted (metadata-only
            // updates may have committed first), and a retry is idempotent; 503 is
            // inside the client's gateway retry codes.
            log.info("event=catalog_refused_shutting_down op={} tenant={} error={}", op, tenant, e.getMessage());
            HttpUtil.send(exchange, 503, "{\"error\":" + MAPPER.writeValueAsString(e.getMessage()) + "}");
        } catch (dev.nexus.service.vectors.UpstreamAuthException e) {
            // Voyage rejected OUR credentials during write_many's server-side embed: an operator/config
            // problem, not a bug in the request. Mirror VectorHandler's arm: 502 with the actionable
            // detail, never the opaque 500 below.
            String detail = clipUpstream(e.getMessage());
            log.error("event=catalog_upstream_auth_failed op={} tenant={} error={}", op, tenant, detail);
            HttpUtil.send(exchange, 502, MAPPER.writeValueAsString(Map.of("error", detail)));
        } catch (dev.nexus.service.vectors.CceEmbedder.CceStatusException e) {
            int upstream = e.status();
            String detail = clipUpstream(e.getMessage());
            if (upstream == 400 || upstream == 413 || upstream == 422) {
                // Voyage refused this request's content (400 "Input cannot contain empty strings" was the
                // case seen; 413 and 422 are the same class). Well-formed as far as this service could tell,
                // unprocessable upstream: 422 carrying Voyage's message so the client sees why. Not in the
                // client's gateway retry codes: resending the same body fails the same way.
                log.warn("event=catalog_upstream_rejected op={} tenant={} upstream_status={} error={}",
                         op, tenant, upstream, detail);
                HttpUtil.send(exchange, 422, MAPPER.writeValueAsString(Map.of(
                    "error", detail, "upstream_status", upstream)));
            } else if (upstream >= 400 && upstream < 500) {
                // Any other upstream 4xx (402 billing, 404 route or model, ...) is not about this request: an
                // operator-side failure, answered 502 like an auth failure. 401/403 and 429 normally never
                // arrive here (UpstreamAuthException and UpstreamRateLimitedException above).
                log.error("event=catalog_upstream_operator_failure op={} tenant={} upstream_status={} error={}",
                          op, tenant, upstream, detail);
                HttpUtil.send(exchange, 502, MAPPER.writeValueAsString(Map.of(
                    "error", detail, "upstream_status", upstream)));
            } else {
                sendUnhandled(exchange, e, op, tenant);
            }
        } catch (Exception e) {
            sendUnhandled(exchange, e, op, tenant);
        } finally {
            coverage.finish(exchange, tenant, armed);
        }
    }

    private static final int UPSTREAM_DETAIL_MAX = 500;

    /** An upstream message for a response or log line: null-safe, and cut at {@link #UPSTREAM_DETAIL_MAX}. */
    static String clipUpstream(String message) {
        if (message == null || message.isBlank()) return "upstream error (no message)";
        return message.length() <= UPSTREAM_DETAIL_MAX ? message
            : message.substring(0, UPSTREAM_DETAIL_MAX) + "...";
    }

    /** The ladder's last arm: the shared typed-DB-error mapping, else an opaque 500 (the cause is logged). */
    private void sendUnhandled(HttpExchange exchange, Exception e, String op, String tenant) throws IOException {
        // Shared typed-DB-error ladder: pool-exhaustion 503 + class-23 409
        // (nexus-h8rf6.2 / nexus-7e057) — see HttpUtil.sendTypedDbError.
        if (!HttpUtil.sendTypedDbError(exchange, e, log, "catalog_handler",
                "op=" + op + " tenant=" + tenant)) {
            log.error("event=catalog_handler_error op={} tenant={} error={}", op, tenant, e.getMessage(), e);
            HttpUtil.send(exchange, 500, "{\"error\":\"internal server error\"}");
        }
    }

    // ══════════════════════════════════════════════════════════════════════════
    // DOCUMENTS
    // ══════════════════════════════════════════════════════════════════════════

    /**
     * nexus-v3w9n Amendment 2: tumbler grammar is enforced HERE, at the HTTP
     * boundary, not by a schema CHECK (deferred to nexus-ia69x — see {@link
     * TumblerGrammar}'s own javadoc for the full rationale). Every route that
     * accepts an explicit {@code tumbler_prefix} or {@code tumbler} from
     * outside validates it BEFORE any repository call; repository methods
     * themselves are untouched. On violation, sends a 400 naming the rule,
     * the offending field, and the value, and returns true so the caller can
     * return immediately without ever reaching the DB.
     */
    private boolean rejectIfBadOwnerPrefix(HttpExchange exchange, String value) throws IOException {
        return rejectIfBadOwnerPrefix(exchange, value, "tumbler_prefix");
    }

    /**
     * {@link #rejectIfBadOwnerPrefix(HttpExchange, String)} for a route that names the owner under another key
     * ({@code owner} on the reconcile routes), so the 400 names the field the caller actually sent.
     */
    private boolean rejectIfBadOwnerPrefix(HttpExchange exchange, String value, String field) throws IOException {
        // Blank/absent is the auto-mint path (server allocates a conforming
        // "1.N" prefix itself) — only a genuinely present value is checked.
        if (value == null || value.isBlank() || TumblerGrammar.isOwnerPrefix(value)) {
            return false;
        }
        sendTumblerGrammarViolation(exchange, field, value);
        return true;
    }

    private boolean rejectIfBadDocumentTumbler(HttpExchange exchange, String value) throws IOException {
        if (value == null || value.isBlank() || TumblerGrammar.isDocumentTumbler(value)) {
            return false;
        }
        sendTumblerGrammarViolation(exchange, "tumbler", value);
        return true;
    }

    private void sendTumblerGrammarViolation(HttpExchange exchange, String field, String value) throws IOException {
        log.warn("event=catalog_handler_tumbler_grammar_violation field={} value={}", field, LogText.escapeControl(value));
        HttpUtil.send(exchange, 400,
            "{\"error\":\"tumbler grammar violation\",\"rule\":\"tumbler-grammar\",\"field\":"
            + MAPPER.writeValueAsString(field) + ",\"value\":" + MAPPER.writeValueAsString(value) + "}");
    }

    /** POST /v1/catalog/register — upsert owner + document row. */
    private void handleRegister(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        // body may contain both owner fields and document fields; repo handles the split
        if (rejectIfBadOwnerPrefix(exchange, (String) body.get("tumbler_prefix"))) return;
        if (rejectIfBadDocumentTumbler(exchange, (String) body.get("tumbler"))) return;
        // nexus-rfvyy.6.6: the owner row and the document row are separate transactions, so a non-boolean
        // 'sensitive' must be refused (IllegalArgumentException, the ladder's 400) BEFORE the owner write, or a
        // refused request would leave an owner row behind.
        if (body.containsKey("tumbler")) { CatalogRepository.sensitiveFlag(body); CatalogRepository.checkDocumentCollection(body); }
        // Owner upsert (if tumbler_prefix present)
        if (body.containsKey("tumbler_prefix")) {
            repo.upsertOwner(tenant, body);
        }
        // Document upsert (if tumbler present)
        if (body.containsKey("tumbler")) {
            repo.upsertDocument(tenant, body);
        }
        HttpUtil.send(exchange, 200, "{\"ok\":true}");
    }

    /** GET /v1/catalog/show?tumbler=<t> — get document by tumbler. */
    private void handleShow(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        String tumbler = queryParam(exchange, "tumbler");
        if (tumbler == null || tumbler.isBlank()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"tumbler query param required\"}"); return;
        }
        // nexus-ekaxn: follow_alias defaults FALSE — byte-identical to the
        // pre-fix response for any client that does not send the param.
        boolean followAlias = boolParam(exchange, "follow_alias", false);
        var doc = repo.getDocument(tenant, tumbler, followAlias);
        if (doc == null) {
            HttpUtil.send(exchange, 404, "{\"error\":\"not found\"}"); return;
        }
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(doc));
    }

    /**
     * GET /v1/catalog/list?limit=N&offset=N&content_type=X&collection=X&corpus=X&owner=X
     *
     * <p>nexus-xoimv: {@code limit}/{@code offset} are now threaded through
     * every filter branch below, not just the terminal (unfiltered) {@code
     * listDocuments} call. THE SEMANTICS ARE DELIBERATELY ASYMMETRIC between
     * "absent from the query string" and "explicit":
     * <ul>
     *   <li>{@code limit} ABSENT — the seven filter branches stay UNBOUNDED
     *       (their pre-xoimv behaviour: {@code documentsByCollection} et al.
     *       never took a limit at all). Naively defaulting the missing param
     *       to 200 here — as the terminal branch always has — would silently
     *       truncate every existing unbounded caller (the client's
     *       {@code all_documents} treats {@code limit==0} as unbounded and
     *       {@code list_by_collection} omits the param entirely when
     *       {@code None}) from "return everything" to "return first page and
     *       drop the rest", with no error to signal the shrinkage.</li>
     *   <li>{@code limit} EXPLICIT — honored verbatim on every branch,
     *       filtered or not.</li>
     *   <li>The terminal (unfiltered) branch is UNCHANGED: it always applied
     *       {@code limit=200} whether or not the caller sent one, and keeps
     *       doing so here — only the seven filter branches gained the
     *       absent/explicit distinction.</li>
     *   <li>{@code offset} has no such asymmetry: absent defaults to 0 on
     *       every branch, which is a no-op regardless of whether the branch
     *       is bounded or unbounded, so it is passed straight through.</li>
     * </ul>
     */
    private void handleList(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        String rawLimit       = queryParam(exchange, "limit");
        boolean limitExplicit = rawLimit != null && !rawLimit.isBlank();
        int limit             = intParam(exchange, "limit",  200);
        int offset            = intParam(exchange, "offset", 0);
        // 0 signals "unbounded" to every documentsBy* filter method below —
        // used ONLY when the caller did not send `limit` at all.
        int filterLimit = limitExplicit ? limit : 0;

        // Optional filter dispatching
        String collection  = queryParam(exchange, "collection");
        String contentType = queryParam(exchange, "content_type");
        String corpus       = queryParam(exchange, "corpus");
        String owner        = queryParam(exchange, "owner");
        String filePath      = queryParam(exchange, "file_path");
        String sourceUri     = queryParam(exchange, "source_uri");
        List<String> contentTypes = CatalogLinksHandler.queryParamAll(exchange, "content_type");
        String sourceUriPrefix    = queryParam(exchange, "source_uri_prefix");

        List<Map<String, Object>> docs;
        if (collection != null && !collection.isBlank()) {
            docs = repo.documentsByCollection(tenant, collection, filterLimit, offset);
        } else if (CatalogLinksHandler.wantsCombinedList(owner, contentTypes, sourceUriPrefix)) {
            docs = linkRoutes.list(tenant, owner, contentTypes, sourceUriPrefix, filterLimit, offset);   // RDR-193 Part A4
        } else if (contentType != null && !contentType.isBlank()) {
            docs = repo.documentsByContentType(tenant, contentType, filterLimit, offset);
        } else if (corpus != null && !corpus.isBlank()) {
            docs = repo.documentsByCorpus(tenant, corpus, filterLimit, offset);
        } else if (owner != null && !owner.isBlank()
                   && filePath != null && !filePath.isBlank()) {
            // GH #1350 Fix B: owner+file_path must filter by BOTH. The owner-only
            // branch below ignored file_path and returned the full owner list,
            // driving the client's docs[0] mis-attribution (silent corruption).
            docs = repo.documentsByOwnerAndFilePath(tenant, owner, filePath, filterLimit, offset);
        } else if (owner != null && !owner.isBlank()) {
            docs = repo.documentsByOwner(tenant, owner, filterLimit, offset);
        } else if (filePath != null && !filePath.isBlank()) {
            docs = repo.documentsByFilePath(tenant, filePath, filterLimit, offset);
        } else if (sourceUri != null && !sourceUri.isBlank()) {
            docs = repo.documentsBySourceUri(tenant, sourceUri, filterLimit, offset);
        } else {
            docs = repo.listDocuments(tenant, limit, offset);
        }
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(Map.of("documents", docs, "count", docs.size())));
    }

    /**
     * GET /v1/catalog/descendants?prefix=&lt;p&gt; — all documents whose
     * tumbler starts with {@code prefix + "."} (T2 nexus/chroma-residue-plan-2026-08-10 §C1).
     *
     * <p>Backs {@code HttpCatalogClient.descendants()}, which previously had
     * no dedicated route and pulled a single unbounded {@code /list} page
     * (500 rows) and filtered client-side — silently truncating any subtree
     * with more than one page of documents (verified 0% coverage on 11 of
     * the 12 largest cloud-catalog subtrees). {@link CatalogRepository
     * #descendants} runs ONE unbounded SQL query ({@code LIKE 'prefix.%'}),
     * so there is no pagination to thread here — the whole point of this
     * route is that the answer is complete by construction, not that it is
     * capped and then paged. Response shape mirrors {@link #handleList}:
     * {@code {"documents": [...], "count": N}}.
     *
     * <p><b>Completeness vs. index-acceleration (substantive critique
     * 2026-08-10, T2 nexus/chroma-residue-C1-T0.1-critique-2026-08-10,
     * finding 2):</b> completeness is guaranteed by construction above —
     * that claim does not depend on any index existing. Whether the {@code
     * LIKE 'prefix.%'} predicate itself is index-accelerated is a SEPARATE,
     * narrower claim: a prefix {@code LIKE} can use the {@code
     * catalog_documents_pk} B-tree on {@code (tenant_id, tumbler)} only
     * under a "C" (or otherwise pattern-indexable, e.g. {@code
     * text_pattern_ops}) collation — {@code scripts/build_pg_bundle.sh}
     * provisions the LOCAL bundle with {@code initdb --no-locale} (C
     * collation), so index-acceleration is confirmed there, but the CLOUD
     * managed PostgreSQL's locale/collation is not provisioned or verified
     * anywhere in this repository, and no {@code text_pattern_ops} index
     * exists on this column. Do not describe this route as "one indexed
     * SQL query" without that caveat — say "complete by construction,
     * index-accelerated only under a pattern-indexable collation, unverified
     * on the managed deployment."
     */
    private void handleDescendants(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        String prefix = queryParam(exchange, "prefix");
        if (prefix == null || prefix.isBlank()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"prefix query param required\"}"); return;
        }
        var docs = repo.descendants(tenant, prefix);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(Map.of("documents", docs, "count", docs.size())));
    }

    /** GET /v1/catalog/search?q=X&content_type=X&limit=N */
    private void handleSearch(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        String q           = queryParam(exchange, "q");
        String contentType = queryParam(exchange, "content_type");
        int limit          = intParam(exchange, "limit", 50);
        if (q == null || q.isBlank()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"q query param required\"}"); return;
        }
        var docs = repo.searchDocuments(tenant, q, contentType, limit);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(Map.of("documents", docs, "count", docs.size())));
    }

    /** POST /v1/catalog/update — update mutable document fields. */
    private void handleUpdate(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        String tumbler = (String) body.get("tumbler");
        if (tumbler == null || tumbler.isBlank()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"'tumbler' required\"}"); return;
        }
        Map<String, Object> fields = new LinkedHashMap<>(body);
        fields.remove("tumbler");
        int updated = repo.updateDocument(tenant, tumbler, fields);
        HttpUtil.send(exchange, 200, "{\"updated\":" + updated + "}");
    }

    /**
     * POST /v1/catalog/update_many — batch-update N documents' mutable fields
     * in ONE round trip (nexus-xedhp, duoak.11 follow-up).
     *
     * <p>Body: {"updates": [{"tumbler": "1.1.3", "head_hash": "...", ...}, ...]}
     * Response: {"updated": [1, 1, 0, ...]}  (per-entry update count, aligned
     * 1:1 with the input — 0 means not found / tombstoned / no-op; a
     * non-updatable-column entry is -1 (marked, not dropped) — the entry's
     * OWN column-whitelist violation does NOT abort the rest of the batch,
     * mirroring register_many's per-doc failure isolation. A malformed
     * *shape* (non-list body, non-object element) is a client bug, not a
     * per-doc data problem, and 400s rather than silently shrinking the
     * response array — mirrors handleManifestWriteMany's review #2 fix.
     *
     * <p>Capped at {@value #MAX_BATCH_DOC_IDS} rows, same bind-limit rationale
     * as register_many.
     */
    @SuppressWarnings("unchecked")
    private void handleUpdateMany(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        Object raw = body.get("updates");
        if (!(raw instanceof List<?> l)) {
            HttpUtil.send(exchange, 400, "{\"error\":\"'updates' must be a list\"}"); return;
        }
        if (l.stream().anyMatch(o -> !(o instanceof Map))) {
            HttpUtil.send(exchange, 400, "{\"error\":\"every 'updates' element must be an object\"}"); return;
        }
        List<Map<String, Object>> updates = l.stream().map(o -> (Map<String, Object>) o).toList();
        if (updates.size() > MAX_BATCH_DOC_IDS) {
            HttpUtil.send(exchange, 400, "{\"error\":\"too many updates (max "
                + MAX_BATCH_DOC_IDS + ")\"}"); return;
        }
        var counts = repo.updateDocumentsMany(tenant, updates);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(Map.of("updated", counts)));
    }

    /**
     * POST /v1/catalog/merge — collapse a duplicate document into its
     * canonical one in ONE transaction (nexus-z4rpi). Replaces the
     * three-call client recipe ({@code update(dup, source_uri='')} +
     * {@code update(canonical, source_uri=<uri>)} + {@code update(dup,
     * alias_of=canonical)}) that {@code ux_catalog_documents_live_source_uri}
     * forces apart and that a failure between any two calls could tear.
     *
     * <p>Body: {"duplicate": "1.1.2", "canonical": "1.1.1"}
     * Response: {"duplicate", "canonical", "source_uri_moved",
     * "links_remapped", "links_collapsed", "links_dropped"} — see
     * {@link CatalogRepository#mergeDocuments} for the exact semantics and
     * refusal conditions. A refusal is a {@link CatalogRepository.MergeRefused},
     * mapped to 409 by the shared catch ladder below.
     */
    private void handleMerge(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        String duplicate = (String) body.get("duplicate");
        String canonical = (String) body.get("canonical");
        if (duplicate == null || duplicate.isBlank()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"'duplicate' required\"}"); return;
        }
        if (canonical == null || canonical.isBlank()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"'canonical' required\"}"); return;
        }
        var result = repo.mergeDocuments(tenant, duplicate, canonical);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(result));
    }

    /**
     * POST /v1/catalog/note_uri_repair — census, and with {@code apply} the rewrite, of NOTE rows whose
     * {@code source_uri} names a collection other than the one the note lives in (nexus-bivz3.24, the repair half of
     * RDR-231 critique Issue 7).
     *
     * <p>Body (all optional): {@code {"apply": false, "limit": 1000, "sample": 20, "tumblers": [...]}}. {@code apply} must be a JSON
     * boolean; {@code limit} (1..{@value #MAX_NOTE_URI_REPAIR_LIMIT}) bounds the rows ONE call rewrites; {@code sample}
     * (0..{@value #MAX_NOTE_URI_REPAIR_SAMPLE}) bounds the example rows listed per class. {@code tumblers} (a list of
     * at most {@value #MAX_BATCH_DOC_IDS}) restricts what {@code apply} rewrites to those rewrite
     * candidates (the census is the tenant's either way); an empty list rewrites none. The response is
     * {@link CatalogRepository#repairStaleNoteUris}'s map. A rewrite onto a URI a live document holds, or holds by the
     * time the UPDATE runs, is the shared {@link CatalogRepository.SourceUriCollision} (409) with nothing written.
     */
    private void handleNoteUriRepair(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        Object rawApply = body.get("apply");
        if (rawApply != null && !(rawApply instanceof Boolean)) {
            HttpUtil.send(exchange, 400, "{\"error\":\"'apply' must be a boolean\"}"); return;
        }
        int limit = boundedInt(body.get("limit"), "limit", 1, MAX_NOTE_URI_REPAIR_LIMIT, DEFAULT_NOTE_URI_REPAIR_LIMIT);
        int sample = boundedInt(body.get("sample"), "sample", 0, MAX_NOTE_URI_REPAIR_SAMPLE, DEFAULT_NOTE_URI_REPAIR_SAMPLE);
        java.util.List<String> only = null;
        Object rawTumblers = body.get("tumblers");
        if (rawTumblers != null) {
            if (!(rawTumblers instanceof List<?> l) || l.stream().anyMatch(o -> !(o instanceof String s) || s.isBlank())) {
                HttpUtil.send(exchange, 400, "{\"error\":\"'tumblers' must be a list of non-blank strings\"}"); return;
            }
            if (l.size() > MAX_BATCH_DOC_IDS) {
                HttpUtil.send(exchange, 400, "{\"error\":\"too many tumblers (max " + MAX_BATCH_DOC_IDS + ")\"}"); return;
            }
            only = l.stream().map(o -> (String) o).toList();
        }
        var result = repo.repairStaleNoteUris(tenant, Boolean.TRUE.equals(rawApply), limit, sample, only);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(result));
    }

    private static final int DEFAULT_NOTE_URI_REPAIR_LIMIT = 1000;
    private static final int MAX_NOTE_URI_REPAIR_LIMIT = 5000;
    private static final int DEFAULT_NOTE_URI_REPAIR_SAMPLE = 20;
    private static final int MAX_NOTE_URI_REPAIR_SAMPLE = 500;

    /** An optional JSON integer field within [min, max]; absent is {@code dflt}, anything else is a 400. */
    private static int boundedInt(Object raw, String field, int min, int max, int dflt) {
        if (raw == null) return dflt;
        if (!(raw instanceof Integer || raw instanceof Long) || ((Number) raw).longValue() < min
                || ((Number) raw).longValue() > max) {
            throw new IllegalArgumentException("'" + field + "' must be an integer from " + min + " to " + max);
        }
        return ((Number) raw).intValue();
    }

    /**
     * POST /v1/catalog/sensitivity — set or clear the document sensitivity flag (nexus-rfvyy.6.5, RDR-243).
     *
     * <p>Body: {@code {"tumblers": ["1.1.3", ...], "sensitive": true|false, "reason": "..."}}.
     * Response: {@code {"updated": [1, 0, ...]}}, positionally aligned with the input like {@code update_many}:
     * {@code 1} the flag changed, {@code 0} it did not (already in that state, unknown or tombstoned tumbler, or
     * a repeat of an earlier entry in the call). A document already in the requested state writes no audit row.
     *
     * <p>This is the ONLY route that lowers the flag. Setting needs no reason; clearing without a non-blank
     * {@code reason} is a 400 before any write. Every change writes an audit row
     * ({@code catalog_sensitivity_changes}) in the same transaction as the flag. {@code sensitive} must be a JSON
     * boolean; {@code tumblers} a non-empty list of strings, at most {@value #MAX_BATCH_DOC_IDS}.
     *
     * <p><b>Actor.</b> Derived server-side from the request's principal: its session id when it has one, else its
     * scope ({@code root|tenant|mint|data}), never the credential hash. Only when there is no principal at all
     * (a direct handler call outside {@code AuthFilter}) does a body {@code actor} apply, falling back to
     * {@code "operator"} (the {@code VectorHandler} precedent), so an authenticated caller cannot name someone else.
     *
     * <p>Package-private so a test can make that direct call: {@link #handle} refuses a request with no
     * principal (no tenant) before it routes here, so through the front door the body-actor branch is not
     * reachable (nexus-rfvyy.6.6).
     */
    @SuppressWarnings("unchecked")
    void handleSensitivity(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        Object raw = body.get("tumblers");
        if (!(raw instanceof List<?> l) || l.isEmpty()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"'tumblers' must be a non-empty list\"}"); return;
        }
        if (l.stream().anyMatch(o -> !(o instanceof String s) || s.isBlank())) {
            HttpUtil.send(exchange, 400, "{\"error\":\"every 'tumblers' element must be a non-blank string\"}"); return;
        }
        if (l.size() > MAX_BATCH_DOC_IDS) {
            HttpUtil.send(exchange, 400, "{\"error\":\"too many tumblers (max " + MAX_BATCH_DOC_IDS + ")\"}"); return;
        }
        if (!(body.get("sensitive") instanceof Boolean sensitive)) {
            HttpUtil.send(exchange, 400, "{\"error\":\"'sensitive' must be a boolean\"}"); return;
        }
        Object rawReason = body.get("reason");
        if (rawReason != null && !(rawReason instanceof String)) {
            HttpUtil.send(exchange, 400, "{\"error\":\"'reason' must be a string\"}"); return;
        }
        String actor;
        var principal = RequestContext.current();
        if (principal != null) {
            actor = principal.session() != null && !principal.session().isBlank() ? principal.session() : principal.scope();
        } else {
            actor = body.get("actor") instanceof String a && !a.isBlank() ? a : "operator";
        }
        var updated = repo.setSensitivity(tenant, (List<String>) l, sensitive, (String) rawReason, actor);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(Map.of("updated", updated)));
    }

    /**
     * POST /v1/catalog/delete_many — batch-tombstone N documents in ONE
     * round trip (nexus-xedhp: completes the update_many/register_many/
     * delete_many batch trio).
     *
     * <p>Body: {"tumblers": ["1.1.3", "1.1.4", ...]}
     * Response: {"deleted": ["1.1.3", ...]}  (the subset of input tumblers
     * that were actually tombstoned — already-deleted or non-existent
     * tumblers are silently excluded, same idempotent semantics as the
     * single-doc DELETE). NOT positionally aligned with the input (unlike
     * update_many) — a duplicate or already-deleted tumbler collapses to
     * one membership check; callers needing per-position outcomes should
     * not assume this response mirrors input order/length.
     *
     * <p>A malformed *shape* (non-list body, non-string element) 400s
     * rather than silently shrinking the input — mirrors
     * handleManifestWriteMany's review #2 fix and handleUpdateMany above.
     *
     * <p>Capped at {@value #MAX_BATCH_DOC_IDS} rows, same bind-limit
     * rationale as register_many / update_many.
     */
    private void handleDeleteMany(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        Object raw = body.get("tumblers");
        if (!(raw instanceof List<?> l)) {
            HttpUtil.send(exchange, 400, "{\"error\":\"'tumblers' must be a list\"}"); return;
        }
        if (l.stream().anyMatch(o -> !(o instanceof String))) {
            HttpUtil.send(exchange, 400, "{\"error\":\"every 'tumblers' element must be a string\"}"); return;
        }
        List<String> tumblers = l.stream().map(o -> (String) o).toList();
        if (tumblers.size() > MAX_BATCH_DOC_IDS) {
            HttpUtil.send(exchange, 400, "{\"error\":\"too many tumblers (max "
                + MAX_BATCH_DOC_IDS + ")\"}"); return;
        }
        var deleted = repo.deleteDocumentsMany(tenant, tumblers);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(Map.of("deleted", deleted)));
    }

    /** DELETE /v1/catalog/delete?tumbler=X */
    private void handleDelete(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"DELETE".equals(method) && !"POST".equals(method)) {
            HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return;
        }
        String tumbler = queryParam(exchange, "tumbler");
        if (tumbler == null || tumbler.isBlank()) {
            // Try body
            Map<String, Object> body = readBody(exchange);
            tumbler = (String) body.get("tumbler");
        }
        if (tumbler == null || tumbler.isBlank()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"'tumbler' required\"}"); return;
        }
        int deleted = repo.deleteDocument(tenant, tumbler);
        HttpUtil.send(exchange, 200, "{\"deleted\":" + deleted + "}");
    }

    /**
     * POST /v1/catalog/restore (nexus-dkymw) — undo a soft delete. The caller
     * {@code nexus.document_restore} (catalog-003-soft-delete.xml, RDR-156
     * P1.2) never had, mirroring {@code /purge-trash}'s own history (nexus-
     * 3ck2g E3 gave {@code nexus.purge_trash} its first caller the same way).
     *
     * <p>Body: {@code {"tumbler": "1.2.3"}}. Response: {@code {"restored": 0|1}}
     * — 1 if a tombstoned row was cleared, 0 if the tumbler is unknown,
     * already live, or its tombstone was already physically reclaimed by
     * {@code nx catalog purge-trash} (nothing left to restore once that has
     * run past the grace window).
     */
    private void handleRestore(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        String tumbler = queryParam(exchange, "tumbler");
        if (tumbler == null || tumbler.isBlank()) {
            Map<String, Object> body = readBody(exchange);
            tumbler = (String) body.get("tumbler");
        }
        if (tumbler == null || tumbler.isBlank()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"'tumbler' required\"}"); return;
        }
        int restored = repo.restoreDocument(tenant, tumbler);
        HttpUtil.send(exchange, 200, "{\"restored\":" + restored + "}");
    }

    /**
     * GET /v1/catalog/trash?limit=&amp;offset= (nexus-dkymw) — this tenant's
     * tombstoned documents, newest-tombstoned first. Read-only counterpart to
     * {@code /restore}: lets an operator see what is restorable before
     * calling {@code nx catalog restore}. Response shape mirrors {@link
     * #handleList}: {@code {"documents": [...], "count": N}}, each entry
     * carrying {@code tumbler}, {@code title}, {@code physical_collection},
     * {@code corpus}, {@code content_type}, {@code file_path}, {@code deleted_at}, {@code sensitive} (the
     * tombstone's own flag) and {@code alias_of} (its canonical's tumbler, or null), so a client can withhold a
     * flagged tombstone's title, following a merged duplicate to its canonical (nexus-rfvyy.9 item 2).
     */
    private void handleTrash(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        int limit  = intParam(exchange, "limit", 200);
        int offset = intParam(exchange, "offset", 0);
        var docs = repo.listTrash(tenant, limit, offset);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(Map.of("documents", docs, "count", docs.size())));
    }

    /**
     * POST /v1/catalog/purge-trash (nexus-3ck2g E3) — the caller {@code
     * nexus.purge_trash} never had (catalog-003-soft-delete.xml:200-296 defined the
     * SECURITY INVOKER function; nothing in the service invoked it, so the stranded-
     * chunk sweep and the physical tombstone GC it implements were both dead code).
     *
     * <p>Body: {@code {"older_than_days": int >= 1 (default 30), "dry_run": bool
     * (default true)}}. {@code dry_run=true}: count-only preview via {@link
     * CatalogRepository#purgeTrashPreview}, no mutation. {@code dry_run=false}:
     * actually purges via {@link CatalogRepository#purgeTrash} — the per-tenant GUC
     * guard (catalog-003-soft-delete.xml:209-216, "cross-tenant purge is not
     * permitted") is enforced INSIDE the SQL function itself, and {@code
     * TenantScope.withTenant} always stamps {@code nexus.tenant} before the function
     * runs, so there is no unscoped call path. Response carries {@code documents_purged}
     * plus per-dim {@code chunks_<dim>_stranded} counts in BOTH modes (preview vs.
     * actual, per the field's own semantics) and {@code dry_run} echoing the mode
     * actually taken. A live (non-dry-run) invocation confirm-gate is the CLIENT's
     * job (mirrors the {@code nx catalog reconcile-stale} pattern) — this route
     * itself does not add its own confirmation step beyond {@code dry_run}'s default.
     */
    private void handlePurgeTrash(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);

        // nexus-3ck2g code-review Minor: a present-but-wrong-typed field (e.g.
        // "older_than_days": "abc") must 400, not silently fall back to the default
        // the way an ABSENT field correctly does.
        int olderThanDays = 30;
        Object olderThanDaysRaw = body.get("older_than_days");
        if (olderThanDaysRaw != null) {
            if (!(olderThanDaysRaw instanceof Number n)) {
                HttpUtil.send(exchange, 400, "{\"error\":\"'older_than_days' must be an integer\"}"); return;
            }
            olderThanDays = n.intValue();
        }
        if (olderThanDays < 1) {
            HttpUtil.send(exchange, 400, "{\"error\":\"'older_than_days' must be >= 1\"}"); return;
        }

        boolean dryRun = true;
        Object dryRunRaw = body.get("dry_run");
        if (dryRunRaw != null) {
            if (!(dryRunRaw instanceof Boolean b)) {
                HttpUtil.send(exchange, 400, "{\"error\":\"'dry_run' must be a boolean\"}"); return;
            }
            dryRun = b;
        }

        Map<String, Object> result = dryRun
            ? repo.purgeTrashPreview(tenant, olderThanDays)
            : repo.purgeTrash(tenant, olderThanDays);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(result));
    }

    /**
     * POST /v1/catalog/ghost-sweep (nexus-29drn) — the operator-facing
     * caller for {@link CatalogRepository#sweepGhostsAndMarkDormant(String,
     * boolean)}, whose only PRODUCTION caller before this route existed was
     * {@link CatalogRepository#ensureGhostSweepRanOnce}'s automatic,
     * at-most-once-per-tenant trigger — there was no way for an operator to
     * run the sweep on demand once that had already fired (Sam's ruling,
     * 2026-09-23: an operator CLI verb, dry-run by default, {@code --apply}
     * to act, backing {@code nx catalog sweep-ghosts}).
     *
     * <p>Body: {@code {"dry_run": bool (default true)}} — same shape and
     * same default-safe posture as {@code /purge-trash} above. Both modes
     * call the EXACT SAME repository method (no separate preview
     * implementation): {@code dry_run=true} classifies every collection row
     * exactly as the real sweep would, without mutating anything; {@code
     * dry_run=false} physically deletes/marks-dormant.
     *
     * <p>Response: {@code {"scanned", "ghosts_deleted", "marked_dormant",
     * "quarantine_held", "ghost_names", "dormant_names", "dry_run"}}. The
     * automatic sweep's durable {@code rdr204_ghost_sweep_v1} marker
     * ({@link CatalogRepository#ensureGhostSweepRanOnce}) is untouched by
     * this route — an operator-triggered sweep (dry-run OR apply) never
     * sets it, so the automatic per-tenant trigger still fires at most once
     * regardless of how many times this route is called.
     */
    private void handleGhostSweep(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);

        boolean dryRun = true;
        Object dryRunRaw = body.get("dry_run");
        if (dryRunRaw != null) {
            if (!(dryRunRaw instanceof Boolean b)) {
                HttpUtil.send(exchange, 400, "{\"error\":\"'dry_run' must be a boolean\"}"); return;
            }
            dryRun = b;
        }

        CatalogRepository.GhostSweepResult result = repo.sweepGhostsAndMarkDormant(tenant, dryRun);
        Map<String, Object> payload = new java.util.LinkedHashMap<>();
        payload.put("scanned", result.scanned());
        payload.put("ghosts_deleted", result.ghostsDeleted());
        payload.put("marked_dormant", result.markedDormant());
        payload.put("quarantine_held", result.quarantineHeld());
        payload.put("ghost_names", result.ghostNames());
        payload.put("dormant_names", result.dormantNames());
        payload.put("dry_run", dryRun);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(payload));
    }

    /** GET /v1/catalog/resolve?file_path=X or ?source_uri=X or ?title=X&collection=X */
    private void handleResolve(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        String filePath   = queryParam(exchange, "file_path");
        String sourceUri  = queryParam(exchange, "source_uri");
        String collection = queryParam(exchange, "collection");
        String title      = queryParam(exchange, "title");

        List<Map<String, Object>> docs;
        if (filePath != null && !filePath.isBlank() && collection != null && !collection.isBlank()) {
            String tumbler = repo.lookupDocByCollectionAndPath(tenant, collection, filePath);
            if (tumbler == null) {
                HttpUtil.send(exchange, 404, "{\"error\":\"not found\"}"); return;
            }
            var doc = repo.getDocument(tenant, tumbler);
            docs = doc != null ? List.of(doc) : List.of();
        } else if (filePath != null && !filePath.isBlank()) {
            docs = repo.documentsByFilePath(tenant, filePath, 0, 0);
        } else if (sourceUri != null && !sourceUri.isBlank()) {
            docs = repo.documentsBySourceUri(tenant, sourceUri, 0, 0);
        } else if (title != null && !title.isBlank()) {
            docs = repo.searchDocuments(tenant, title, null, 10);
        } else {
            HttpUtil.send(exchange, 400, "{\"error\":\"file_path, source_uri, or title required\"}"); return;
        }
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(Map.of("documents", docs)));
    }

    /**
     * GET /v1/catalog/by_title?title=X[&owner=P][&content_type=C][&chunk_count=N] — EVERY live
     * document whose title equals X exactly (bead nexus-gacz0). Response shape mirrors
     * {@link #handleList}: {@code {"documents": [...], "count": N}}. {@code owner} is a tumbler
     * prefix (descendants only), {@code content_type} an equality filter, {@code chunk_count} a
     * non-negative integer equality filter ({@code 0}: the ghosts, documents with no chunks);
     * all optional. Unbounded, ordered by tumbler (text order under the database collation). An
     * empty or absent {@code title}, or a {@code chunk_count} that is not a non-negative
     * integer, is 400, never "match everything". Tenant-scoped
     * like every route here; an engine without it answers 404 from the dispatcher's default arm,
     * which a client reads as "fall back".
     */
    private void handleByTitle(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        String title = queryParam(exchange, "title");
        if (title == null || title.isEmpty()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"title query param required\"}"); return;
        }
        Integer chunkCount = null;
        String rawChunkCount = queryParam(exchange, "chunk_count");
        if (rawChunkCount != null && !rawChunkCount.isBlank()) {
            try {
                chunkCount = Integer.parseInt(rawChunkCount.trim());
            } catch (NumberFormatException e) {
                chunkCount = -1;
            }
            if (chunkCount < 0) {
                HttpUtil.send(exchange, 400, "{\"error\":\"'chunk_count' must be a non-negative integer\"}"); return;
            }
        }
        var docs = repo.documentsByTitle(tenant, title,
                queryParam(exchange, "owner"), queryParam(exchange, "content_type"), chunkCount);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(Map.of("documents", docs, "count", docs.size())));
    }

    /** GET /v1/catalog/stats */
    private void handleStats(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        var stats = repo.stats(tenant);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(stats));
    }

    // ══════════════════════════════════════════════════════════════════════════
    // LINKS
    // ══════════════════════════════════════════════════════════════════════════

    /** POST /v1/catalog/link — upsert link. */
    private void handleLink(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        boolean created;
        try {
            created = repo.upsertLink(tenant, body);
        } catch (CatalogRepository.DanglingEndpointException e) {
            // nexus-9ssih: a MACHINE-READABLE 400 — the auto-linker counts
            // skipped_missing_endpoint off `code`, and must not confuse this
            // with the generic malformed-body 400 the outer ladder produces.
            Map<String, Object> payload = new LinkedHashMap<>();
            payload.put("error", e.getMessage());
            payload.put("code", "dangling_endpoint");
            payload.put("missing", e.missing());
            HttpUtil.send(exchange, 400, MAPPER.writeValueAsString(payload));
            return;
        }
        HttpUtil.send(exchange, 200, "{\"ok\":true,\"created\":" + created + "}");
    }

    /** POST /v1/catalog/unlink — delete link(s). */
    private void handleUnlink(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        String fromT    = (String) body.get("from_tumbler");
        String toT      = (String) body.get("to_tumbler");
        String linkType = (String) body.get("link_type");
        int deleted;
        if (fromT != null && toT != null && linkType != null) {
            deleted = repo.deleteLink(tenant, fromT, toT, linkType);
        } else {
            // Bulk delete
            String createdBy       = (String) body.get("created_by");
            String createdAtBefore = (String) body.get("created_at_before");
            deleted = repo.bulkDeleteLinks(tenant, fromT, toT, linkType, createdBy, createdAtBefore);
        }
        HttpUtil.send(exchange, 200, "{\"deleted\":" + deleted + "}");
    }

    /**
     * GET /v1/catalog/links?tumbler=X&direction=out|in|both&link_type=X
     *
     * <p>Returns direct neighbors of the tumbler (depth=1) in the given direction.
     * Used by catalog_links MCP tool.
     */
    private void handleLinks(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        String tumbler   = queryParam(exchange, "tumbler");
        String direction = queryParam(exchange, "direction");
        String linkType  = queryParam(exchange, "link_type");
        // RDR-168 njrcn.5: optional comma-separated link_types for a server-side IN filter
        // (multi-type callers no longer fetch every edge and filter client-side). link_types
        // takes precedence; falls back to the single link_type; null = no type filter.
        String linkTypesRaw = queryParam(exchange, "link_types");
        List<String> linkTypes = null;
        if (linkTypesRaw != null && !linkTypesRaw.isBlank()) {
            linkTypes = java.util.Arrays.stream(linkTypesRaw.split(","))
                .map(String::trim).filter(s -> !s.isEmpty()).toList();
        } else if (linkType != null && !linkType.isBlank()) {
            linkTypes = List.of(linkType);
        }
        if (tumbler == null || tumbler.isBlank()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"tumbler query param required\"}"); return;
        }
        if (direction == null) direction = "both";

        List<Map<String, Object>> linksFrom = List.of();
        List<Map<String, Object>> linksTo   = List.of();
        if ("out".equals(direction) || "both".equals(direction)) {
            linksFrom = repo.linksFrom(tenant, tumbler, linkTypes);
        }
        if ("in".equals(direction) || "both".equals(direction)) {
            linksTo = repo.linksTo(tenant, tumbler, linkTypes);
        }
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(
            Map.of("links_from", linksFrom, "links_to", linksTo)));
    }

    /**
     * GET /v1/catalog/link_query?from_tumbler=X&to_tumbler=X&link_type=X
     *                             &created_by=X&limit=N&offset=N&created_at_before=ISO
     *                             &direction=out|in|both&tumbler=X
     */
    private void handleLinkQuery(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        String fromT           = queryParam(exchange, "from_tumbler");
        String toT             = queryParam(exchange, "to_tumbler");
        String linkType        = queryParam(exchange, "link_type");
        String createdBy       = queryParam(exchange, "created_by");
        String createdAtBefore = queryParam(exchange, "created_at_before");
        String direction       = queryParam(exchange, "direction");
        String tumbler         = queryParam(exchange, "tumbler");
        int limit              = intParam(exchange, "limit",  50);
        int offset             = intParam(exchange, "offset", 0);
        var links = repo.queryLinks(tenant, fromT, toT, linkType, createdBy, createdAtBefore, limit, offset,
                                    direction, tumbler);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(Map.of("links", links, "count", links.size())));
    }

    /**
     * POST /v1/catalog/traverse — BFS graph traversal.
     *
     * <p>Request: {"seeds": [...], "link_types": [...], "direction": "both", "depth": 1,
     *           "scope_filter": {"collections": ["name", ...]} or {"subtree": "1.2"}}
     * (nexus-jypmj.1.13: {@code scope_filter} optional)
     * Response: {"nodes": [...], "edges": [...]} plus, only when a {@code scope_filter} was sent,
     * {@code "scope_filter": {"applied": true, "kind": "collections|subtree", "collection_count": N
     * (collections) or "subtree": "1.2" (subtree), "dropped_out_of_scope": N}}
     *
     * <p>{@code seeds} capped at {@value #MAX_BATCH_DOC_IDS} (found during
     * CatalogHandlerEnvelopeConformanceGateTest authorship): the BFS's first
     * round uses the raw seeds list directly in a jOOQ {@code .in(...)} — the
     * 500-node MAX_GRAPH_NODES cap in {@link CatalogRepository#graphBFS}
     * bounds the REACHABLE set, not this initial IN-list, so an oversized
     * seeds array reached the bind-parameter risk uncapped.
     */
    @SuppressWarnings("unchecked")
    private void handleTraverse(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        Object rawSeeds = body.get("seeds");
        List<String> seeds = rawSeeds instanceof List<?> l
            ? l.stream().filter(o -> o instanceof String).map(o -> (String) o).toList()
            : List.of();
        if (seeds.size() > MAX_BATCH_DOC_IDS) {
            // NOTE for cap-sizing: the scoring callers of the batch reads
            // (src/nexus/scoring.py chunk_counts_for_docs / links_from_batch)
            // wrap these calls in a broad except and DEGRADE — they lose the
            // scoring signal on a 400, they do not crash. That degrade-not-
            // crash contract is load-bearing if a corpus="all" aggregation
            // ever exceeds the cap; do not narrow their except arms without
            // adding client-side paging first.
            HttpUtil.send(exchange, 400, "{\"error\":\"too many seeds (max "
                + MAX_BATCH_DOC_IDS + ")\"}"); return;
        }
        Object rawTypes = body.get("link_types");
        List<String> linkTypes = rawTypes instanceof List<?> l
            ? l.stream().filter(o -> o instanceof String).map(o -> (String) o).toList()
            : List.of();
        String direction = (String) body.getOrDefault("direction", "both");
        int depth = body.get("depth") instanceof Number n ? n.intValue() : 1;
        // nexus-ybj1b: the client has always sent this; the server used to drop
        // it on the floor, which broke the contract in BOTH directions — the
        // default stopped excluding implements-heuristic (reinstating the 2:1
        // flood for every service-mode user) and the opt-in became a no-op.
        // ABSENT means false, which is the correct default: exclude.
        boolean includeHeuristic = Boolean.TRUE.equals(body.get("include_heuristic"));
        // nexus-jypmj.1.13 (RDR-232 s3): OPTIONAL {collections:[...]} or {subtree:"..."} scope predicate, applied before the
        // 500-node cut; the reply then carries a `scope_filter` marker. ABSENT means no predicate and a
        // reply byte-identical to before. A malformed value is a 400 (IllegalArgumentException), never a
        // silently unfiltered walk, because a caller that asked for containment must not get none.
        GraphScopeFilter scope = GraphScopeFilter.parse(body.get("scope_filter"));
        var result = repo.graphBFS(tenant, seeds, linkTypes, direction, depth, includeHeuristic, scope);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(result));
    }

    // ══════════════════════════════════════════════════════════════════════════
    // MANIFEST
    // ══════════════════════════════════════════════════════════════════════════

    /**
     * Extracts and validates the required top-level {@code collection} field
     * (RDR-191, Hal ruling 2026-08-12): writers SEND the collection, the
     * engine STAMPS it verbatim — no default, no inference, no silent
     * omission. Sends 400 and returns {@code null} on a missing/blank value;
     * callers must check for {@code null} and return immediately.
     */
    private static String requireCollection(HttpExchange exchange, Map<String, Object> body) throws IOException {
        Object raw = body.get("collection");
        if (!(raw instanceof String collection) || collection.isBlank()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"'collection' required\"}");
            return null;
        }
        return collection;
    }

    /** POST /v1/catalog/manifest/write — replace manifest (atomic delete + insert). */
    @SuppressWarnings("unchecked")
    private void handleManifestWrite(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        String docId = (String) body.get("doc_id");
        if (docId == null || docId.isBlank()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"'doc_id' required\"}"); return;
        }
        String collection = requireCollection(exchange, body);
        if (collection == null) return;
        List<Map<String, Object>> rows = strictRows(body.get("rows"));
        requireCanonicalChashes(rows);
        repo.writeManifest(tenant, docId, collection, rows);
        HttpUtil.send(exchange, 200, "{\"ok\":true,\"count\":" + rows.size() + "}");
    }

    /**
     * POST /v1/catalog/manifest/append
     *
     * <p>RDR-223 P1.1 (bead nexus-z0o2p.2): optional {@code "chunks": [{"chash",
     * "text", "metadata"}, ...]}, the same element shape as {@code write_many}'s.
     * When present, the chunk rows the appended {@code rows} reference land in the
     * SAME transaction as those rows (via {@link dev.nexus.service.db.CombinedWriteService#appendCombined}),
     * embedded under the RDR-181 existence partition. The response then also carries
     * {@code chunks_written}, {@code chunks_deduped}, {@code embed_skipped} and
     * {@code embed_embedded}; the presence of {@code chunks_written} is a client's
     * only runtime signal that this engine understood {@code chunks} (an old engine
     * silently drops the unknown field). Optional {@code "force_re_embed"} mirrors
     * {@code write_many}. 503 when no {@code CombinedWriteService} is wired. Absent
     * {@code chunks} is byte-for-byte the pre-RDR-223 path and response.
     *
     * <p>nexus-z0o2p.29: two rows at one {@code position} are a 400 naming the position, with or
     * without {@code chunks}, before any chunk is written.
     */
    private void handleManifestAppend(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        String docId = (String) body.get("doc_id");
        if (docId == null || docId.isBlank()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"'doc_id' required\"}"); return;
        }
        String collection = requireCollection(exchange, body);
        if (collection == null) return;
        List<Map<String, Object>> rows = strictRows(body.get("rows"));
        requireCanonicalChashes(rows);
        // Validated up front, before any transaction: a refusal on the LAST append of a
        // multi-batch write, after its rows would already have committed, must never
        // read as a lost batch (nexus-z0o2p.1 finding 4).
        List<String> sweepChashes = parseSweepChashes(body.get("sweep_chashes"));
        Object rawChunks = body.get("chunks");
        if (rawChunks != null) {
            if (combinedWriteService == null) {
                HttpUtil.send(exchange, 503, "{\"error\":\"combined write not configured"
                    + " (no CombinedWriteService)\"}");
                return;
            }
            List<Map<String, Object>> chunks = parseChunks(rawChunks);
            if (chunks.size() > MAX_CHUNKS_PER_APPEND) {
                HttpUtil.send(exchange, 400, "{\"error\":\"too many chunks (max "
                    + MAX_CHUNKS_PER_APPEND + ")\"}"); return;
            }
            boolean forceReEmbed = Boolean.TRUE.equals(body.get("force_re_embed"));
            if (observeChunkKeys(exchange, tenant, collection, "manifest/append", chunks)) return;
            var combined = combinedWriteService.appendCombined(
                tenant, collection, docId, rows, chunks, forceReEmbed, sweepChashes,
                parseEmbeddingModel(body.get("embedding_model")), parseMetadataMode(body));
            if (combined.tokens() > 0) {
                exchange.getResponseHeaders().set(
                    VectorHandler.USAGE_TOKENS_HEADER, Long.toString(combined.tokens()));
            }
            HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(combined.response()));
            return;
        }
        if (!sweepChashes.isEmpty()) {
            // sweep_chashes without chunks: an append (possibly sweep-only, empty rows) that
            // sweeps after its commit. No embed, so no CombinedWriteService is needed.
            var outcome = repo.appendManifestChunks(
                tenant, docId, collection, rows, null, null, sweepChashes);
            Map<String, Object> response = new LinkedHashMap<>();
            response.put("ok", true);
            response.put("count", rows.size());
            outcome.addSweepFieldsTo(response);
            HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(response));
            return;
        }
        repo.appendManifestChunks(tenant, docId, collection, rows);
        HttpUtil.send(exchange, 200, "{\"ok\":true,\"count\":" + rows.size() + "}");
    }

    /**
     * Most {@code chunks} one {@code append} or {@code append_many} request carries (the 300-record
     * write cap). {@code write_many} is deliberately NOT capped: the released client sends it with
     * up to {@code NX_ONNX_LOCAL_UPSERT_CHUNK_CAP} chunks, which has no upper bound. Both append
     * routes are new, so no released client can be refused.
     */
    private static final int MAX_CHUNKS_PER_APPEND = 300;

    /**
     * POST /v1/catalog/manifest/append_many (RDR-223 P1.4, bead nexus-z0o2p.5).
     *
     * <p>Body {@code {"collection": "...", "docs": [{"doc_id", "rows", "sweep_chashes"?}, ...],
     * "chunks"?: [{"chash","text","metadata"}, ...], "force_re_embed"?}}: {@code write_many}'s
     * request shape with append semantics. Each document is appended (rows upserted BY
     * POSITION) in its own transaction, together with the chunk rows its own rows reference
     * (from the request-level {@code chunks}), and its {@code sweep_chashes} are swept after
     * its own commit. A failing document rolls back alone. Caps: {@value #MAX_BATCH_DOC_IDS}
     * docs, {@value #MAX_CHUNKS_PER_APPEND} chunks, {@link
     * CatalogRepository#MAX_SWEEP_CHASHES_PER_APPEND} {@code sweep_chashes} per document.
     * Response: {@code {docs, rows, failed_doc_ids, failed, chunks_written, swept,
     * sweep_skipped, sweep_detail, results}} plus, when {@code chunks} was sent,
     * {@code chunks_deduped}/{@code embed_skipped}/{@code embed_embedded} and the
     * {@code X-Nexus-Usage-Tokens} header; {@code results} is one entry per document in
     * request order. 503 for {@code chunks} with no {@code CombinedWriteService}.
     */
    @SuppressWarnings("unchecked")
    private void handleManifestAppendMany(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        if (!(body.get("docs") instanceof List<?> l)) {
            HttpUtil.send(exchange, 400, "{\"error\":\"'docs' must be a list\"}"); return;
        }
        if (l.stream().anyMatch(o -> !(o instanceof Map))) {
            HttpUtil.send(exchange, 400, "{\"error\":\"every 'docs' element must be an object\"}"); return;
        }
        if (l.size() > MAX_BATCH_DOC_IDS) {
            HttpUtil.send(exchange, 400, "{\"error\":\"too many docs (max "
                + MAX_BATCH_DOC_IDS + ")\"}"); return;
        }
        String collection = requireCollection(exchange, body);
        if (collection == null) return;
        // Every document is validated up front, so the whole request 400s before ANY transaction.
        List<Map<String, Object>> docs = new ArrayList<>(l.size());
        for (int d = 0; d < l.size(); d++) {
            Map<String, Object> in = (Map<String, Object>) l.get(d);
            try {
                if (!(in.get("doc_id") instanceof String docId) || docId.isBlank()) {
                    throw new IllegalArgumentException("'doc_id' required");
                }
                List<Map<String, Object>> rows = strictRows(in.get("rows"));
                requireCanonicalChashes(rows);
                requireWellFormedExpected(rows);
                Map<String, Object> doc = new LinkedHashMap<>();
                doc.put("doc_id", docId);
                doc.put("rows", rows);
                doc.put("sweep_chashes", parseSweepChashes(in.get("sweep_chashes")));
                Map<String, Object> complete = parseDocComplete(in.get("complete"));
                if (complete != null) doc.put("complete", complete);
                docs.add(doc);
            } catch (IllegalArgumentException e) {
                throw new IllegalArgumentException("docs[" + d + "]." + e.getMessage());
            }
        }
        Object rawChunks = body.get("chunks");
        List<Map<String, Object>> chunks = null;
        if (rawChunks != null) {
            if (combinedWriteService == null) {
                HttpUtil.send(exchange, 503, "{\"error\":\"combined write not configured"
                    + " (no CombinedWriteService)\"}");
                return;
            }
            chunks = parseChunks(rawChunks);
            if (chunks.size() > MAX_CHUNKS_PER_APPEND) {
                HttpUtil.send(exchange, 400, "{\"error\":\"too many chunks (max "
                    + MAX_CHUNKS_PER_APPEND + ")\"}"); return;
            }
        }
        if (chunks == null) {
            // No embed: the rows reference chunks that already exist. Same repository entry point,
            // so the response shape is the one the chunks path returns, minus the embed counts.
            HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(
                repo.appendManifestMany(tenant, collection, docs, null)));
            return;
        }
        boolean forceReEmbed = Boolean.TRUE.equals(body.get("force_re_embed"));
        if (observeChunkKeys(exchange, tenant, collection, "manifest/append_many", chunks)) return;
        var combined = combinedWriteService.appendManyCombined(tenant, collection, docs, chunks, forceReEmbed,
            parseEmbeddingModel(body.get("embedding_model")), parseMetadataMode(body));
        if (combined.tokens() > 0) {
            exchange.getResponseHeaders().set(
                VectorHandler.USAGE_TOKENS_HEADER, Long.toString(combined.tokens()));
        }
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(combined.response()));
    }

    /** The chunk-metadata allow-list (RDR-236 Phase 4 Step 2, nexus-6pfgb.66): true when it answered the 422 and the caller returns. */
    private boolean observeChunkKeys(HttpExchange exchange, String tenant, String collection, String route,
                                     List<Map<String, Object>> chunks) throws IOException {
        List<Object> metadatas = new ArrayList<>(chunks.size());
        for (Map<String, Object> chunk : chunks) {
            metadatas.add(chunk.get("metadata"));
        }
        return ChunkKeyGate.refused(exchange, chunkKeyCheck, tenant, collection, route, metadatas, chunks.size());
    }

    /** Most keys one request may name in {@code metadata_delete_keys}. */
    private static final int MAX_METADATA_DELETE_KEYS = 64;

    /**
     * The request's metadata write mode (RDR-223, bead nexus-z0o2p.13): optional {@code
     * "metadata_merge": true} makes the combined routes MERGE the incoming chunk metadata into
     * the stored metadata of a chash that already exists (stored minus {@code
     * metadata_delete_keys}, then the incoming keys) instead of replacing it, the semantics of
     * {@code /v1/vectors/upsert-chunks}. Absent or false is the replace behaviour every earlier
     * client gets. {@code metadata_delete_keys} (an array of non-blank strings, at most {@value
     * #MAX_METADATA_DELETE_KEYS}) names the keys the writer owns and dropped from this write;
     * it is refused without {@code metadata_merge}. Only chunks are affected, so both fields are
     * ignored on a request that carries no {@code chunks}.
     */
    static dev.nexus.service.db.CombinedWriteService.MetadataMode parseMetadataMode(Map<String, Object> body) {
        Object rawMerge = body.get("metadata_merge");
        if (rawMerge != null && !(rawMerge instanceof Boolean)) {
            throw new IllegalArgumentException("'metadata_merge' must be a boolean");
        }
        boolean merge = Boolean.TRUE.equals(rawMerge);
        Object rawKeys = body.get("metadata_delete_keys");
        List<String> keys = new ArrayList<>();
        if (rawKeys != null) {
            if (!(rawKeys instanceof List<?> l)) {
                throw new IllegalArgumentException("'metadata_delete_keys' must be an array of strings");
            }
            if (l.size() > MAX_METADATA_DELETE_KEYS) {
                throw new IllegalArgumentException("'metadata_delete_keys' has " + l.size()
                    + " keys; the limit is " + MAX_METADATA_DELETE_KEYS);
            }
            for (Object o : l) {
                if (!(o instanceof String k) || k.isBlank()) {
                    throw new IllegalArgumentException(
                        "'metadata_delete_keys' must be an array of non-blank strings");
                }
                keys.add(k);
            }
        }
        return new dev.nexus.service.db.CombinedWriteService.MetadataMode(merge, keys);
    }

    /**
     * The request's top-level {@code embedding_model} (RDR-223 P1.5): the model that produced
     * any {@code embedding} a chunk carries. Absent or null is {@code null}; the service refuses
     * a request whose chunks carry vectors and this is absent, or names another model than the
     * collection's.
     */
    private static String parseEmbeddingModel(Object raw) {
        if (raw == null) return null;
        if (!(raw instanceof String model)) {
            throw new IllegalArgumentException("'embedding_model' must be a string");
        }
        return model;
    }

    /**
     * Validates one {@code append_many} document's optional {@code complete} (RDR-223 fix round,
     * bead nexus-z0o2p.19): {@code {content_hash: non-blank string, chunk_count: integer >= 0}},
     * the pair {@code write_many}'s {@code complete} map carries (there the row count is the
     * request's rows, which for a replace is the whole manifest; an append sees only a part of the
     * manifest, so the caller states the manifest ROW count it expects). Absent or null is no stamp.
     * Throws {@link IllegalArgumentException} (mapped to 400) naming the problem.
     */
    private static Map<String, Object> parseDocComplete(Object raw) {
        if (raw == null) return null;
        if (!(raw instanceof Map<?, ?> m)) {
            throw new IllegalArgumentException("'complete' must be an object {content_hash, chunk_count}");
        }
        if (!(m.get("content_hash") instanceof String hash) || hash.isBlank()) {
            throw new IllegalArgumentException("complete.content_hash required (non-blank string)");
        }
        Object count = m.get("chunk_count");
        if (!(count instanceof Integer || count instanceof Long || count instanceof Short)
                || ((Number) count).longValue() < 0 || ((Number) count).longValue() > Integer.MAX_VALUE) {
            throw new IllegalArgumentException("complete.chunk_count required (integer >= 0)");
        }
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("content_hash", hash);
        out.put("chunk_count", ((Number) count).intValue());
        return out;
    }

    /**
     * Validates {@code sweep_chashes} (RDR-223 P1.3): absent or null is no sweep; otherwise a
     * list of canonical 64-hex chashes, at most {@link
     * CatalogRepository#MAX_SWEEP_CHASHES_PER_APPEND}. Throws {@link IllegalArgumentException}
     * (mapped to 400) naming the offending element or the cap.
     */
    private static List<String> parseSweepChashes(Object raw) {
        if (raw == null) return List.of();
        if (!(raw instanceof List<?> l)) {
            throw new IllegalArgumentException("'sweep_chashes' must be a list");
        }
        List<String> out = new ArrayList<>(l.size());
        for (int i = 0; i < l.size(); i++) {
            if (!(l.get(i) instanceof String s)) {
                throw new IllegalArgumentException("sweep_chashes[" + i + "]: every element must be a string");
            }
            out.add(dev.nexus.service.db.Chash.requireCanonical(s, "sweep_chashes[" + i + "]"));
        }
        // Size last: an element that is not a chash is the more specific complaint.
        return CatalogRepository.normalizeSweepChashes(out);
    }

    /**
     * Validates and normalizes a combined-write {@code chunks} payload (RDR-223:
     * shared by {@code write_many} and {@code append}): a list of objects, each
     * with a canonical 64-hex {@code chash} and a string {@code text}. Throws
     * {@link IllegalArgumentException} (mapped to 400 by the dispatcher) naming the
     * offending element.
     */
    @SuppressWarnings("unchecked")
    private static List<Map<String, Object>> parseChunks(Object rawChunks) {
        if (!(rawChunks instanceof List<?> cl)) {
            throw new IllegalArgumentException("'chunks' must be a list");
        }
        List<Map<String, Object>> chunks = new ArrayList<>(cl.size());
        for (int i = 0; i < cl.size(); i++) {
            if (!(cl.get(i) instanceof Map)) {
                throw new IllegalArgumentException("chunks[" + i + "]: every element must be an object");
            }
            Map<String, Object> chunk = new LinkedHashMap<>((Map<String, Object>) cl.get(i));
            if (!(chunk.get("chash") instanceof String chashStr)) {
                throw new IllegalArgumentException("chunks[" + i + "]: 'chash' required (string)");
            }
            chunk.put("chash", dev.nexus.service.db.Chash.requireCanonical(chashStr, "chunks[" + i + "]"));
            if (!(chunk.get("text") instanceof String)) {
                throw new IllegalArgumentException("chunks[" + i + "]: 'text' required (string)");
            }
            // RDR-223 P1.5: an optional client-supplied vector. Shape only here; its length and
            // the request's embedding_model are checked against the collection by the service.
            Object embedding = chunk.get("embedding");
            if (embedding != null) {
                if (!(embedding instanceof List<?> nums)) {
                    throw new IllegalArgumentException("chunks[" + i + "]: 'embedding' must be an array of numbers");
                }
                for (Object n : nums) {
                    if (!(n instanceof Number)) {
                        throw new IllegalArgumentException(
                            "chunks[" + i + "]: 'embedding' contains a non-numeric component");
                    }
                }
            }
            chunks.add(chunk);
        }
        return chunks;
    }

    /**
     * POST /v1/catalog/manifest/write_many (bead nexus-u2kwq).
     *
     * <p>Body {@code {"docs": [{"doc_id": "...", "rows": [<same row shape as
     * /manifest/write>]}, ...]}}. Each doc is REPLACED in its own transaction
     * (delete all rows + insert + set documents.chunk_count = rows.size();
     * per-doc atomicity, cross-doc isolation) via
     * {@link CatalogRepository#writeManifestMany}. Cap {@value #MAX_BATCH_DOC_IDS}
     * docs. Response 200 {@code {docs: N_ok, rows: M_total, failed_doc_ids: [...]}}.
     *
     * <p>Optional {@code "sweep": true} (nexus-eslkl / T2
     * nexus/design-eslkl-hook-lock-narrowing §8.1, default {@code false} —
     * BACKWARD COMPATIBLE, an omitted field is byte-for-byte the pre-eslkl
     * behaviour): folds nexus-39upx's superseded-vector sweep into each
     * doc's own transaction server-side. See
     * {@link CatalogRepository#writeManifestMany(String, List, String, Map, boolean)}
     * for the exact guard. Adds {@code swept}/{@code sweep_skipped}/
     * {@code sweep_detail} to the response, zero/empty when
     * {@code sweep=false}.
     *
     * <p><b>RDR-191 (Hal ruling 2026-08-12).</b> Top-level {@code
     * "collection"} is REQUIRED ALWAYS — not merely when {@code chunks} is
     * present — and applies to every doc in this call (the caller already
     * batches per collection). Missing or blank -> 400. The engine stamps it
     * verbatim on every manifest row; it never infers one.
     *
     * <p><b>nexus-kl2z6 increment 1 — the COMBINED WRITE.</b> Optional
     * {@code "chunks": [{"chash", "text", "metadata"}, ...]}.
     * When {@code chunks} is present, each doc's manifest write AND the
     * chunk VECTOR rows its own manifest references land in the SAME
     * per-doc transaction (T2 {@code design-kl2z6-combined-write} §0) via
     * {@link dev.nexus.service.db.CombinedWriteService}. Absent {@code
     * chunks} is BACKWARD COMPATIBLE, byte-for-byte the pre-kl2z6 path
     * (design memo §5.1) — including the response shape: {@code
     * chunks_written} appears ONLY when this call carried {@code chunks}
     * (design memo §5.2 — the ONLY runtime signal a client has that this
     * engine understands the combined write; an old engine silently drops
     * the unknown {@code chunks} field with no error). Optional {@code
     * "force_re_embed"} mirrors {@code /v1/vectors/upsert-chunks}' escape
     * from the RDR-181 existence-partition. 503 when no {@link
     * dev.nexus.service.db.CombinedWriteService} is wired (matches {@link
     * VectorHandler}'s absent-backend pattern).
     *
     * <p>nexus-z0o2p.29: only the chunks that the rows of a REGISTERED doc of the request list are
     * embedded or refreshed. An unlisted chunk is left alone (a refresh would reset its {@code
     * last_written_at}), and the response's {@code chunks_unreferenced} counts the distinct chashes
     * left out, as on {@code append} and {@code append_many}.
     */
    @SuppressWarnings("unchecked")
    private void handleManifestWriteMany(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        Object raw = body.get("docs");
        // Review #2: malformed shapes must 400, not no-op as a false 200
        // (mirrors handleAssignMany; a wrong key or element type is a
        // client bug and silence would mask it).
        if (!(raw instanceof List<?> l)) {
            HttpUtil.send(exchange, 400, "{\"error\":\"'docs' must be a list\"}"); return;
        }
        if (l.stream().anyMatch(o -> !(o instanceof Map))) {
            HttpUtil.send(exchange, 400, "{\"error\":\"every 'docs' element must be an object\"}"); return;
        }
        List<Map<String, Object>> docs =
            l.stream().map(o -> (Map<String, Object>) o).toList();
        if (docs.size() > MAX_BATCH_DOC_IDS) {
            HttpUtil.send(exchange, 400, "{\"error\":\"too many docs (max "
                + MAX_BATCH_DOC_IDS + ")\"}"); return;
        }
        // RDR-191 (Hal ruling 2026-08-12): top-level 'collection' is REQUIRED
        // ALWAYS, not only when 'chunks' is present — it applies to every doc
        // in this call (the caller already batches per collection). Validated
        // up front, same discipline as the per-doc rows validation below.
        String collection = requireCollection(exchange, body);
        if (collection == null) return;
        // Validate every doc's rows up front — the whole batch 400s before
        // ANY per-doc transaction runs (nexus-z4skl: no more reason-less
        // failed_doc_ids for a malformed chash).
        for (int d = 0; d < docs.size(); d++) {
            try {
                // strictRows (not castRows): the repo re-extracts the ORIGINAL
                // rows list, so a silently-filtered junk element here would
                // reappear mid-transaction — reject the shape up front.
                requireCanonicalChashes(strictRows(docs.get(d).get("rows")));
            } catch (IllegalArgumentException e) {
                throw new IllegalArgumentException("docs[" + d + "]." + e.getMessage());
            }
        }
        // nexus-5xn3k.2 (memo §3.3): optional {"complete": {doc_id: content_hash}}
        // stamps completion inside the SAME per-doc transaction — no extra
        // round trip on the hot flush-grain repo path.
        Map<String, String> complete = null;
        Object rawComplete = body.get("complete");
        if (rawComplete instanceof Map<?, ?> m) {
            complete = new LinkedHashMap<>();
            for (var e : m.entrySet()) {
                // stacked-review item 4: a JSON null value (e.g. {"doc_id": null})
                // must NOT become the 4-character string "null" via
                // String.valueOf(e.getValue()) — that would silently stamp a
                // bogus literal content_hash. Treat a null value as ABSENT: the
                // doc_id is simply not in the completion set, same as if the
                // caller had omitted the key entirely.
                if (e.getValue() == null) continue;
                complete.put(String.valueOf(e.getKey()), String.valueOf(e.getValue()));
            }
        }
        // ABSENT/null/non-Boolean means false — same "explicit true only" idiom
        // as handleAssignMany's cross_collection default (only inverted: sweep
        // is opt-IN, cross_collection is opt-OUT), so an in-flight client
        // built against the pre-eslkl 3-arg shape gets identical behaviour.
        boolean sweep = Boolean.TRUE.equals(body.get("sweep"));

        // nexus-kl2z6 increment 1: optional combined-write payload. `chunks`
        // ABSENT (the common case, and every pre-kl2z6 caller) takes the
        // untouched byte-for-byte-compatible path below.
        Object rawChunks = body.get("chunks");
        if (rawChunks != null) {
            if (combinedWriteService == null) {
                HttpUtil.send(exchange, 503, "{\"error\":\"combined write not configured"
                    + " (no CombinedWriteService)\"}");
                return;
            }
            // 'collection' already validated above (required unconditionally).
            List<Map<String, Object>> chunks = parseChunks(rawChunks);
            boolean forceReEmbed = Boolean.TRUE.equals(body.get("force_re_embed"));
            if (observeChunkKeys(exchange, tenant, collection, "manifest/write_many", chunks)) return;
            var combined = combinedWriteService.writeManyCombined(
                tenant, collection, chunks, docs, complete, sweep, forceReEmbed,
                parseEmbeddingModel(body.get("embedding_model")), parseMetadataMode(body));
            if (combined.tokens() > 0) {
                exchange.getResponseHeaders().set(
                    VectorHandler.USAGE_TOKENS_HEADER, Long.toString(combined.tokens()));
            }
            HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(combined.response()));
            return;
        }

        var result = repo.writeManifestMany(tenant, docs, collection, complete, sweep);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(result));
    }

    /**
     * GET /v1/catalog/manifest/get?doc_id=X
     *
     * <p>nexus-kzso5 (RDR-191 follow-up, ADDITIVE wire change): each row in
     * {@code rows} now also carries the row's own {@code collection} —
     * {@link dev.nexus.service.db.CatalogRepository#getManifest}'s
     * caller-supplied, NOT NULL RDR-191 truth, independent of the owning
     * document's {@code physical_collection}. Old clients that don't know
     * the key simply ignore it.
     */
    private void handleManifestGet(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        String docId = queryParam(exchange, "doc_id");
        if (docId == null || docId.isBlank()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"doc_id query param required\"}"); return;
        }
        var rows = repo.getManifest(tenant, docId);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(Map.of("rows", rows, "count", rows.size())));
    }

    /** POST /v1/catalog/manifest/purge */
    private void handleManifestPurge(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        String docId = (String) body.get("doc_id");
        if (docId == null || docId.isBlank()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"'doc_id' required\"}"); return;
        }
        int deleted = repo.purgeManifest(tenant, docId);
        HttpUtil.send(exchange, 200, "{\"deleted\":" + deleted + "}");
    }

    /**
     * GET /v1/catalog/manifest/chashes?collection=X[&with_tombstone_protected=1]
     *
     * <p>nexus-zewg3 (ADDITIVE wire change, OPT-IN): passing
     * {@code with_tombstone_protected=1} (or {@code =true}) makes the envelope
     * also carry {@code tombstone_protected_count} — of the chashes above, how
     * many are held alive ONLY by a pending tombstone (never by a live
     * document, tenant-wide) rather than a live document, per {@link
     * CatalogRepository#tombstoneProtectedChunkCount}. {@code nx t3 gc}'s own
     * alive-set diff cannot make this distinction (both classes stay in
     * {@code chashes} equally per nexus-dkymw), so the client reads this
     * field to report it instead of re-deriving it client-side. Old clients
     * that don't know the key simply ignore it (same pattern as
     * nexus-kzso5's per-row {@code collection} addition above).
     *
     * <p>The count is computed ONLY when requested: this route is not
     * {@code nx t3 gc}-exclusive — {@code nexus.indexer._prune_deleted_files}
     * calls the plain (no-param) form on EVERY {@code nx index repo} run, and
     * that caller never reads the field, so it must not pay for the three
     * extra {@code strandedChunkCount} queries the count costs (critique T2
     * nexus/critique-nexus-zewg3-engine-side Significant 1).
     */
    private void handleManifestChashes(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        String collection = queryParam(exchange, "collection");
        if (collection == null || collection.isBlank()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"collection query param required\"}"); return;
        }
        var chashes = repo.chashesForCollection(tenant, collection);
        // nexus-ir6eh: the count is a TRUNCATION DEFENCE, not a convenience.
        // The client classifies chunks absent from this list as orphans and the
        // indexer GC deletes them, so a PARTIALLY-delivered list silently
        // destroys live data. A fully-missing list is already guarded client-side
        // (indexer manifest_empty_skipping_gc); a short one was not detectable at
        // all. The client reconciles len(chashes) == count before any orphan
        // classification and aborts on mismatch.
        var list = new ArrayList<>(chashes);
        String withTombstoneProtectedParam = queryParam(exchange, "with_tombstone_protected");
        boolean withTombstoneProtected = "1".equals(withTombstoneProtectedParam)
            || "true".equalsIgnoreCase(withTombstoneProtectedParam);
        Map<String, Object> envelope = withTombstoneProtected
            ? Map.of("chashes", list, "count", list.size(),
                     "tombstone_protected_count", repo.tombstoneProtectedChunkCount(tenant, collection))
            : Map.of("chashes", list, "count", list.size());
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(envelope));
    }

    /** POST /v1/catalog/manifest/docs_for_chashes */
    @SuppressWarnings("unchecked")
    private void handleDocsForChashes(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        Object raw = body.get("chashes");
        List<String> chashes = raw instanceof List<?> l
            ? l.stream().filter(o -> o instanceof String).map(o -> (String) o).toList()
            : List.of();
        // nexus-uu4b9: cap the IN-list well under PostgreSQL's 32767-parameter
        // Bind limit (mirrors handleManifestGetMany's identical guard below) —
        // this endpoint had NO cap, so an unbounded chash list went straight
        // into a jOOQ IN toward that hard limit.
        if (chashes.size() > MAX_BATCH_DOC_IDS) {
            HttpUtil.send(exchange, 400, "{\"error\":\"too many chashes (max "
                + MAX_BATCH_DOC_IDS + ")\"}"); return;
        }
        var docs = repo.docsForChashes(tenant, chashes);
        // nexus-ocf52: this list is the union guard for the superseded-vector
        // sweep — a chash is hard-deleted from T3 iff no tumbler here
        // references it, so a partially-delivered list silently destroys a
        // live shared row. The client reconciles len(tumblers) == count before
        // any delete decision (same contract as nexus-ir6eh's chashes/count
        // in handleManifestChashes above).
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(
            Map.of("tumblers", docs, "count", docs.size())));
    }

    /**
     * POST /v1/catalog/manifest/chash_positions (nexus-opxwd): {@code {chashes: [...]}}
     * in, {@code {rows: [{chash, doc_id, position, chunk_count}], count: N}} out.
     * Search's reverse lookup, with a payload proportional to the hits rather than
     * to the referencing documents' full manifests. Same IN-list cap as its
     * siblings; the client reconciles {@code len(rows) == count}.
     *
     * <p>nexus-6pfgb.58 (ADDITIVE): the optional request key {@code "include_tombstoned": true} adds
     * {@code "tombstoned": [{chash, doc_id, position, collection}], "tombstoned_count": N} to the reply, the manifest
     * rows of TOMBSTONED documents holding one of the chashes ({@link dev.nexus.service.db.CatalogRepository#tombstonedChashHolders}).
     * {@code rows} and {@code count} are unchanged by it, and without the key (or with anything but {@code true}) the
     * reply is byte-identical to before. An engine that predates the key ignores it and sends no {@code tombstoned},
     * which a client reads as "this engine cannot say", never as "none".
     */
    @SuppressWarnings("unchecked")
    private void handleChashPositions(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        Object raw = body.get("chashes");
        List<String> chashes = raw instanceof List<?> l
            ? l.stream().filter(o -> o instanceof String).map(o -> (String) o).toList()
            : List.of();
        if (chashes.size() > MAX_BATCH_DOC_IDS) {
            HttpUtil.send(exchange, 400, "{\"error\":\"too many chashes (max "
                + MAX_BATCH_DOC_IDS + ")\"}"); return;
        }
        var rows = repo.chashPositions(tenant, chashes);
        if (Boolean.TRUE.equals(body.get("include_tombstoned"))) {
            var tombstoned = repo.tombstonedChashHolders(tenant, chashes);
            HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(
                Map.of("rows", rows, "count", rows.size(),
                       "tombstoned", tombstoned, "tombstoned_count", tombstoned.size())));
            return;
        }
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(
            Map.of("rows", rows, "count", rows.size())));
    }

    /**
     * POST /v1/catalog/manifest/get_many (nexus-7lm3q)
     *
     * <p>Batch-fetch manifest rows for multiple doc_ids in a single round-trip,
     * replacing the N per-doc {@code /manifest/get} loop issued by
     * {@code _attach_doc_ids_from_catalog} in {@code search_engine.py}.
     *
     * <p>Request body:  {@code {"doc_ids": ["tumbler1", "tumbler2", ...]}}
     * Response body:   {@code {"manifests": {"tumbler1": [rows...], "tumbler2": [rows...]}}}
     *
     * <p>Doc_ids with no manifest rows are absent from the response map.
     *
     * <p>nexus-jypmj.6 (ADDITIVE): optional {@code "max_rows_per_doc": N} returns a document longer than N
     * rows as an even sample of N (first and last included; {@link dev.nexus.service.db.ManifestRowSample}),
     * and adds {@code "max_rows_per_doc": N} (the echo) and {@code "row_counts": {doc_id: true row count}} to
     * the reply. Absent, the reply is unchanged.
     *
     * <p>nexus-kzso5 (RDR-191 follow-up, ADDITIVE wire change): each row now
     * also carries the row's own {@code collection} — same field, same
     * rationale as {@link #handleManifestGet}'s javadoc above. Old clients
     * that don't know the key simply ignore it.
     */
    @SuppressWarnings("unchecked")
    private void handleManifestGetMany(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        Object raw = body.get("doc_ids");
        List<String> docIds = raw instanceof List<?> l
            ? l.stream().filter(o -> o instanceof String).map(o -> (String) o).toList()
            : List.of();
        if (docIds.isEmpty()) {
            HttpUtil.send(exchange, 200, "{\"manifests\":{},\"count\":0}"); return;
        }
        // nexus-7lm3q review (CR High-2 / critic Sig-1): cap the IN-list well
        // under PostgreSQL's 32767-parameter Bind limit. The sole production
        // caller (search_engine fan-out) is bounded by the 300-result cap and
        // the Python client batches at 500, but the endpoint must not trust the
        // caller — admin tooling / future consumers could submit a larger list.
        if (docIds.size() > MAX_BATCH_DOC_IDS) {
            HttpUtil.send(exchange, 400, "{\"error\":\"too many doc_ids (max "
                + MAX_BATCH_DOC_IDS + ")\"}"); return;
        }
        // nexus-jypmj.6: OPTIONAL per-document row limit. A JSON integer >= 1 or absent; anything else is a
        // 400 (a limit the engine would silently ignore reads to the caller as a full manifest it asked to
        // have cut).
        Integer maxRowsPerDoc = null;
        if (body.containsKey("max_rows_per_doc")) {
            Object limit = body.get("max_rows_per_doc");
            if (!(limit instanceof Integer || limit instanceof Long) || ((Number) limit).longValue() < 1
                || ((Number) limit).longValue() > Integer.MAX_VALUE) {
                HttpUtil.send(exchange, 400, "{\"error\":\"'max_rows_per_doc' must be a positive integer\"}"); return;
            }
            maxRowsPerDoc = ((Number) limit).intValue();
        }
        Map<String, Integer> rowCounts = new LinkedHashMap<>();
        var manifests = repo.getManifestMany(tenant, docIds, maxRowsPerDoc, rowCounts);
        // nexus-b9puj: same union-guard chain as nexus-ocf52 (handleDocsForChashes),
        // one hop deeper — get_manifests fails loud on a page FAILURE (500) but
        // cannot detect a silently truncated page. The count lets the client
        // reconcile manifests.size() == count before trusting a page as complete.
        Map<String, Object> reply = new LinkedHashMap<>();
        reply.put("manifests", manifests);
        reply.put("count", manifests.size());
        if (maxRowsPerDoc != null) {
            // The marker: an engine without this field never echoes it, so a client tells "the limit ran"
            // from "the limit was ignored" without trusting the status. row_counts is the true live row
            // count of each returned document (a sample is shorter than its document).
            reply.put("max_rows_per_doc", maxRowsPerDoc);
            reply.put("row_counts", rowCounts);
        }
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(reply));
    }

    /**
     * POST /v1/catalog/manifest/chashes_many (nexus-eslkl / T2
     * nexus/design-eslkl-hook-lock-narrowing §8.1)
     *
     * <p>Batch-fetch just the chash list for multiple doc_ids in ONE round
     * trip — the batched twin of the superseded-vector sweep's per-doc
     * "before" read ({@code reader.get_chunk_chashes(doc_id)},
     * {@code mcp_infra.py:1465}). Same shape as {@link #handleManifestGetMany}
     * but chash-only (no position/line/char payload) — the sweep needs
     * nothing else, and the lighter response collapses the client's N
     * before-reads (one per flushed doc) to 1 call per flush.
     *
     * <p>Request body:  {@code {"doc_ids": ["tumbler1", "tumbler2", ...]}}
     * Response body:   {@code {"chashes": {"tumbler1": [chash...], "tumbler2": [chash...]}, "count": N}}
     *
     * <p>Doc_ids with no manifest rows are absent from the response map.
     * {@code count} is the number of doc_ids present in the map (same
     * truncation-defense convention as {@code handleManifestGetMany}'s
     * {@code manifests.size()}), not the total chash count.
     */
    @SuppressWarnings("unchecked")
    private void handleManifestChashesMany(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        Object raw = body.get("doc_ids");
        List<String> docIds = raw instanceof List<?> l
            ? l.stream().filter(o -> o instanceof String).map(o -> (String) o).toList()
            : List.of();
        if (docIds.isEmpty()) {
            HttpUtil.send(exchange, 200, "{\"chashes\":{},\"count\":0}"); return;
        }
        // Same cap + rationale as handleManifestGetMany/handleResolveMany: well under
        // PostgreSQL's 32767-parameter Bind limit.
        if (docIds.size() > MAX_BATCH_DOC_IDS) {
            HttpUtil.send(exchange, 400, "{\"error\":\"too many doc_ids (max "
                + MAX_BATCH_DOC_IDS + ")\"}"); return;
        }
        var chashesByDoc = repo.getChunkChashesMany(tenant, docIds);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(
            Map.of("chashes", chashesByDoc, "count", chashesByDoc.size())));
    }

    /**
     * GET /v1/catalog/resolve_span?span_chash=<hex32>&collection=<name>  (nexus-njrcn.4)
     *
     * <p>Resolves a chunk chash (64-hex canonical only — the legacy 32-hex
     * chash_alias resolution route was retired at nexus-lgdel.l1) within a
     * specific collection to its text and metadata. The client parses the
     * full span string client-side and sends only the truncated chash +
     * collection so the server does a simple keyed lookup.
     *
     * <p>Response: {@code {"chunk_text": "...", "metadata": {...}, "chunk_hash": "...", "sensitive": false}}
     * or 404 on miss. Optional {@code sensitivity=exclude} (nexus-rfvyy.7.4, RDR-243; any other value is a 400) makes
     * a chunk with a live sensitive owner a miss; {@code sensitive} is true when any live owner is sensitive.
     */
    private void handleResolveSpan(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        String spanChash = queryParam(exchange, "span_chash");
        String collection = queryParam(exchange, "collection");
        if (spanChash == null || spanChash.isBlank() || collection == null || collection.isBlank()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"span_chash and collection query params required\"}"); return;
        }
        boolean excludeSensitive = dev.nexus.service.vectors.ChunkSensitivity.excludeFlag(queryParam(exchange, "sensitivity"));
        var result = repo.resolveSpan(tenant, collection, spanChash, excludeSensitive);
        if (result == null) {
            HttpUtil.send(exchange, 404, "{\"error\":\"chunk not found\"}"); return;
        }
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(result));
    }

    /**
     * GET /v1/catalog/resolve_chash?chash=<hex32>[&prefer_collection=<name>]  (nexus-njrcn.4)
     *
     * <p>Globally resolves a chunk chash (64-hex canonical, RDR-180; across all dim tables) to its text,
     * metadata, owning collection, and doc_id. Tie-breaks by prefer_collection (if
     * provided) then newest created_at.
     *
     * <p>Response: {@code {"chash": "...", "chunk_hash": "...", "physical_collection": "...",
     * "doc_id": "...", "chunk_text": "...", "metadata": {...}, "sensitive": false}} or 404 on miss. Optional
     * {@code sensitivity=exclude} (nexus-rfvyy.7.4, RDR-243; any other value is a 400) skips candidates with a live
     * sensitive owner; {@code sensitive} is true when any live owner of the returned chunk is sensitive.
     */
    private void handleResolveChash(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        String chash = queryParam(exchange, "chash");
        if (chash == null || chash.isBlank()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"chash query param required\"}"); return;
        }
        String preferCollection = queryParam(exchange, "prefer_collection"); // may be null
        boolean excludeSensitive = dev.nexus.service.vectors.ChunkSensitivity.excludeFlag(queryParam(exchange, "sensitivity"));
        var result = repo.resolveChash(tenant, chash, preferCollection, excludeSensitive);
        if (result == null) {
            HttpUtil.send(exchange, 404, "{\"error\":\"chunk not found\"}"); return;
        }
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(result));
    }

    /**
     * GET /v1/catalog/resolve_chunk?tumbler=<4-segment chunk address> (nexus-gc2ze)
     *
     * <p>Mirrors the local {@code Catalog.resolve_chunk} contract
     * (catalog_docs.py): chunks are implicit addresses — the catalog stores
     * document-level rows only, and chunk sub-addresses are resolved on
     * demand from the document's {@code chunk_count}. Splits the tumbler
     * into its document prefix (first 3 segments) and chunk index (4th
     * segment), then delegates the lookup + range-check to
     * {@link CatalogRepository#resolveChunk}.
     *
     * <p>400 if {@code tumbler} has fewer than 4 segments (not a chunk
     * address) or the 4th segment is not an integer; 404 if the document is
     * missing or the chunk index is out of range.
     *
     * <p>Response: {@code {"document_tumbler", "chunk_index",
     * "physical_collection", "title", "content_type"}}.
     */
    private void handleResolveChunk(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        String tumbler = queryParam(exchange, "tumbler");
        if (tumbler == null || tumbler.isBlank()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"tumbler query param required\"}"); return;
        }
        String[] segments = tumbler.split("\\.");
        if (segments.length < 4) {
            HttpUtil.send(exchange, 400, "{\"error\":\"tumbler is not a chunk address (need >= 4 segments)\"}"); return;
        }
        int chunkIndex;
        try {
            chunkIndex = Integer.parseInt(segments[3]);
        } catch (NumberFormatException e) {
            HttpUtil.send(exchange, 400, "{\"error\":\"invalid chunk segment\"}"); return;
        }
        String docTumbler = segments[0] + "." + segments[1] + "." + segments[2];
        var result = repo.resolveChunk(tenant, docTumbler, chunkIndex);
        if (result == null) {
            HttpUtil.send(exchange, 404, "{\"error\":\"not found\"}"); return;
        }
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(result));
    }

    /**
     * POST /v1/catalog/resolve_many (nexus-7lm3q)
     *
     * <p>Batch-resolve multiple doc_ids to full document entries in a single
     * round-trip, replacing the N per-doc {@code /show?tumbler=X} calls issued
     * by {@code _attach_display_paths} in {@code search_engine.py}.
     *
     * <p>Request body:  {@code {"doc_ids": ["tumbler1", "tumbler2", ...]}}
     * Response body:   {@code {"entries": {"tumbler1": {doc...}, "tumbler2": {doc...}}}}
     *
     * <p>Doc_ids with no matching document are absent from the response map.
     */
    @SuppressWarnings("unchecked")
    private void handleResolveMany(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        Object raw = body.get("doc_ids");
        List<String> docIds = raw instanceof List<?> l
            ? l.stream().filter(o -> o instanceof String).map(o -> (String) o).toList()
            : List.of();
        if (docIds.isEmpty()) {
            HttpUtil.send(exchange, 200, "{\"entries\":{}}"); return;
        }
        // nexus-7lm3q review (CR High-2 / critic Sig-1): see handleManifestGetMany —
        // cap the IN-list under PostgreSQL's 32767-parameter Bind limit.
        if (docIds.size() > MAX_BATCH_DOC_IDS) {
            HttpUtil.send(exchange, 400, "{\"error\":\"too many doc_ids (max "
                + MAX_BATCH_DOC_IDS + ")\"}"); return;
        }
        var entries = repo.resolveMany(tenant, docIds);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(Map.of("entries", entries)));
    }

    /**
     * POST /v1/catalog/list_by_file_paths (nexus-1vc0n)
     *
     * <p>Batch owner-agnostic file_path lookup: N paths -> every LIVE
     * document for each, in one round trip. Backs the batched
     * {@code nx index repo} registrar's cross-owner mint announcement —
     * see {@link CatalogRepository#documentsByFilePaths}'s javadoc for the
     * full rationale.
     *
     * <p>Request body:  {@code {"file_paths": ["path1", "path2", ...]}}
     * Response body:   {@code {"documents": {"path1": [doc...], "path2": [doc...]}}}
     *
     * <p>Paths with no live document are absent from the response map.
     */
    @SuppressWarnings("unchecked")
    private void handleListByFilePaths(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        Object raw = body.get("file_paths");
        List<String> filePaths = raw instanceof List<?> l
            ? l.stream().filter(o -> o instanceof String).map(o -> (String) o).toList()
            : List.of();
        if (filePaths.isEmpty()) {
            HttpUtil.send(exchange, 200, "{\"documents\":{}}"); return;
        }
        // Same cap + rationale as handleManifestGetMany/handleResolveMany: well
        // under PostgreSQL's 32767-parameter Bind limit. The Python client pages
        // at 300 (src/nexus/db/limits.py QUOTAS.MAX_RECORDS_PER_WRITE) but the
        // endpoint must not trust the caller.
        if (filePaths.size() > MAX_BATCH_DOC_IDS) {
            HttpUtil.send(exchange, 400, "{\"error\":\"too many file_paths (max "
                + MAX_BATCH_DOC_IDS + ")\"}"); return;
        }
        var documents = repo.documentsByFilePaths(tenant, filePaths);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(Map.of("documents", documents)));
    }

    /**
     * POST /v1/catalog/manifest/resync
     *
     * <p>Recomputes {@code documents.chunk_count} for a given document by counting
     * rows in {@code catalog_document_chunks}.  Fixes the discrepancy that arises
     * when the client-pushed {@code chunk_count} in the upsert is stale or wrong.
     *
     * <p>Request body: {@code {"doc_id": "<tumbler>"}}
     * Response body:   {@code {"updated": <0|1>, "chunk_count": <N>}}
     *
     * <p>Exposes {@link CatalogRepository#resyncChunkCount} over HTTP so the Python
     * client's {@code resync_chunk_count_cache} becomes a real reconciliation call
     * instead of a no-op (bug nexus-0jq9u).
     */
    private void handleManifestResync(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        String docId = (String) body.get("doc_id");
        if (docId == null || docId.isBlank()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"'doc_id' required\"}"); return;
        }
        int updated = repo.resyncChunkCount(tenant, docId);
        var doc = repo.getDocument(tenant, docId);
        int chunkCount = doc != null && doc.get("chunk_count") instanceof Number n
            ? n.intValue() : 0;
        HttpUtil.send(exchange, 200,
            "{\"updated\":" + updated + ",\"chunk_count\":" + chunkCount + "}");
    }

    // ══════════════════════════════════════════════════════════════════════════
    // OWNERS
    // ══════════════════════════════════════════════════════════════════════════

    private void handleOwnerUpsert(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        if (rejectIfBadOwnerPrefix(exchange, (String) body.get("tumbler_prefix"))) return;
        repo.upsertOwner(tenant, body);
        HttpUtil.send(exchange, 200, "{\"ok\":true}");
    }

    /** The owner routes whose bodies live in {@link CatalogOwnerRoutes} (RDR-254 P1-S2). */
    private void handleOwnerList(HttpExchange exchange, String tenant, String method) throws IOException { ownerRoutes.list(exchange, tenant, method); }
    private void handleOwnerDeactivate(HttpExchange exchange, String tenant, String method) throws IOException { ownerRoutes.deactivate(exchange, tenant, method); }
    private void handleOwnerReactivate(HttpExchange exchange, String tenant, String method) throws IOException { ownerRoutes.reactivate(exchange, tenant, method); }
    private void handleOwnersSweepNextSeqDrift(HttpExchange exchange, String tenant, String method) throws IOException { ownerRoutes.sweepNextSeqDrift(exchange, tenant, method); }
    private void handleOwnerByRepo(HttpExchange exchange, String tenant, String method) throws IOException { ownerRoutes.byRepo(exchange, tenant, method); }
    private void handleOwnerByName(HttpExchange exchange, String tenant, String method) throws IOException { ownerRoutes.byName(exchange, tenant, method); }
    private void handleOwnerHeadHash(HttpExchange exchange, String tenant, String method) throws IOException { ownerRoutes.headHash(exchange, tenant, method); }
    private void handleOwnerShow(HttpExchange exchange, String tenant, String method) throws IOException { ownerRoutes.show(exchange, tenant, method); }
    private void handleOwnerByType(HttpExchange exchange, String tenant, String method) throws IOException { ownerRoutes.byType(exchange, tenant, method); }

    /** POST /v1/catalog/documents/move (RDR-254): the body is {@link CatalogMoveRoutes#documentsMove}. */
    private void handleDocumentsMove(HttpExchange exchange, String tenant, String method) throws IOException { moveRoutes.documentsMove(exchange, tenant, method); }

    /** POST /v1/catalog/owners/move (RDR-254): the body is {@link CatalogMoveRoutes#ownersMove}. */
    private void handleOwnersMove(HttpExchange exchange, String tenant, String method) throws IOException { moveRoutes.ownersMove(exchange, tenant, method); }

    /** GET /v1/catalog/owners/next_seq_drift?limit=N (nexus-f3yqd): the read-only form of the sweep above; the body is {@link CatalogCensusRoutes#nextSeqDrift}. */
    private void handleNextSeqDriftRead(HttpExchange exchange, String tenant, String method) throws IOException { censusRoutes.nextSeqDrift(exchange, tenant, method); }

    /** GET /v1/catalog/index-run/census?limit=N (nexus-f3yqd): the body is {@link CatalogCensusRoutes#indexRunCensus}. */
    private void handleIndexRunCensus(HttpExchange exchange, String tenant, String method) throws IOException {
        censusRoutes.indexRunCensus(exchange, tenant, method);
    }

    // ══════════════════════════════════════════════════════════════════════════
    // COLLECTIONS
    // ══════════════════════════════════════════════════════════════════════════

    private void handleCollectionUpsert(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        // RDR-229 P3.8: a body naming a collection_id is refused (400) before anything is written, the profile seed below
        // included.
        dev.nexus.service.db.CollectionMint.refuseSuppliedId(body);
        // RDR-229 P3.6: a refused label writes nothing, so it is judged before the lazy profile seed below, which
        // commits on its own. A NEW label gets the whole rule; an existing row keeps its label whatever it is (the
        // repository applies the same rule inside the registration, this only moves the refusal ahead of the seed).
        // A name that is present but not a string is a 400 here, as on the other collection routes (before r2 it reached
        // the INSERT). A missing or blank name is P3.8's mint branch and falls through to the repository.
        Object rawName = body.get("name");
        if (rawName != null && !(rawName instanceof String)) {
            HttpUtil.send(exchange, 400, "{\"error\":\"name must be a string\"}"); return;
        }
        if (rawName instanceof String label && !label.isBlank()) {
            CollectionLabel.requireStorable(label);
            if (!repo.collectionExists(tenant, label)) {
                CollectionLabel.validateUserLabel(label);
            }
        }
        // RDR-204 Phase 1 (bead nexus-ft04v.6/.8): this IS the single choke
        // point for "register a collection" (the client's
        // register_collection() -> POST /v1/catalog/collections/upsert ->
        // here) — the lazy, per-content-type embedding_profile seed for a
        // cloud tenant fires BEFORE the registration decision below, not
        // after (bead nexus-ft04v.8 ADDED SCOPE / ordering fix): repo
        // .upsertCollection now READS this tenant's profile row for the
        // request's content type to decide the collection's embedding_model,
        // so a tenant with no profile row yet must be seeded first, in its
        // own committed transaction, or that read sees nothing.
        // combinedWriteService is null only when this handler was built with
        // no EmbedderRouter available (the 1-arg constructor, e.g. some
        // tests); no router means no mode decision to seed from, so the seed
        // is skipped, not defaulted — repo.upsertCollection falls back to the
        // request's own embedding_model in that case (see its javadoc).
        if (combinedWriteService != null) {
            Object contentType = body.get("content_type");
            if (contentType instanceof String s) {
                // bead nexus-ft04v.8 fix (coordinator-reported regression, 2026-09-07):
                // content types are free-form on the client — this never throws for an
                // unmapped value any more (EmbedderRouter#seedEmbeddingProfileForContentType
                // falls back to the "unknown" CCE bucket token instead of refusing), so
                // registration can never 400 on an unrecognised content_type.
                combinedWriteService.seedEmbeddingProfileForContentType(tenant, s);
            }
        }
        if (!(body.get("name") instanceof String registeredName) || registeredName.isBlank()) {
            // RDR-229 P3.8: no name, the engine mints one and answers the row it registered (collection_id, name and
            // the attributes), beside the "ok" every answer of this route has carried.
            Map<String, Object> minted = new LinkedHashMap<>(repo.mintCollection(tenant, body, true));
            minted.put("ok", true);
            HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(minted));
            return;
        }
        repo.upsertCollection(tenant, body, true);
        HttpUtil.send(exchange, 200, "{\"ok\":true}");
    }

    /**
     * GET /v1/catalog/collections/list — optional {@code content_type} and
     * {@code lifecycle_state} query filters (RDR-204 Phase 2, bead nexus-ft04v.24).
     *
     * Absent/blank filters reproduce the pre-P2.4 unfiltered result exactly (a
     * pre-Phase-2 client sending neither param is unaffected). Follows {@link
     * #handleList}'s own blank-is-absent convention for optional query params.
     *
     * <p>nexus-bc7ps: {@code lifecycle_state} is validated. A named state is an exact
     * match, {@code all} is the same as absent, and any other value is a 400 naming the
     * accepted set rather than a silently empty list. Routing consumers pass {@code live}
     * so a {@code quarantine-<name>} row never reaches a name parser; the default stays
     * the full inventory. See {@link CatalogRepository#normalizeLifecycleFilter}.
     */
    private void handleCollectionList(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        String contentType = queryParam(exchange, "content_type");
        String lifecycleFilter;
        try {
            lifecycleFilter = CatalogRepository.normalizeLifecycleFilter(queryParam(exchange, "lifecycle_state"));
        } catch (IllegalArgumentException e) {
            HttpUtil.send(exchange, 400, MAPPER.writeValueAsString(Map.of("error", e.getMessage())));
            return;
        }
        var colls = repo.listCollections(tenant,
            (contentType != null && !contentType.isBlank()) ? contentType : null,
            lifecycleFilter);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(Map.of("collections", colls)));
    }

    /**
     * {@code GET /v1/catalog/embedding_profile} (RDR-204 Phase 2, bead
     * nexus-ft04v.33, engine half): the calling tenant's install-scoped
     * embedding profile, one row per content type, as {@code {"profile":
     * [{content_type, embedding_model, dimension}, ...], "count": N}}.
     * Read-only; an unprofiled tenant gets {@code count: 0} and an empty
     * list, never a default (see {@link CatalogRepository#embeddingProfile}).
     * The client accessor is Phase 3 work and is deliberately absent.
     */
    private void handleEmbeddingProfile(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        var rows = repo.embeddingProfile(tenant);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(Map.of("profile", rows, "count", rows.size())));
    }

    private void handleCollectionGet(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        String name = queryParam(exchange, "name");
        if (name == null || name.isBlank()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"name required\"}"); return;
        }
        var coll = repo.getCollection(tenant, name);
        if (coll == null) { HttpUtil.send(exchange, 404, "{\"error\":\"not found\"}"); return; }
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(coll));
    }

    /**
     * {@code POST /v1/catalog/collections/set_aspects_enabled} (RDR bead
     * nexus-l46pu, follow-up to nexus-kk4ut): set {@code catalog_collections
     * .aspects_enabled} for one row. Body: {@code {name, aspects_enabled}}.
     * 400 on a missing/blank name or a non-boolean {@code aspects_enabled};
     * 404 when the collection is not registered (same guard-in-the-handler
     * shape as the sibling verb {@link #handleCollectionSupersede}, whose
     * 404 comment nexus-hz785 this mirrors) — a set on a typo'd name must
     * fail loud, not silently update zero rows. 400 (round-2 critic item 4,
     * T2 critique-nexus-l46pu-tenant-wide-aspects-enabled) when the row's
     * {@code content_type} is not {@code docs} — {@code aspects_enabled}
     * only ever gates the docs__ prose-extraction path, so setting it on
     * anything else is a no-op dressed up as a real setting. Logs a
     * structured {@code event=collection_aspects_enabled_set} line on every
     * successful write (round-2 fix round item 4, audit trail) — this is a
     * tenant-wide setting with no other durable record of who changed it.
     */
    private void handleCollectionSetAspectsEnabled(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        String name = (String) body.get("name");
        Object enabledObj = body.get("aspects_enabled");
        if (name == null || name.isBlank() || !(enabledObj instanceof Boolean enabled)) {
            HttpUtil.send(exchange, 400, "{\"error\":\"name and aspects_enabled (boolean) required\"}"); return;
        }
        Map<String, Object> row = repo.getCollection(tenant, name);
        if (row == null) {
            HttpUtil.send(exchange, 404,
                "{\"error\":" + MAPPER.writeValueAsString("collection not found: " + name) + "}"); return;
        }
        Object contentType = row.get("content_type");
        if (!"docs".equals(contentType)) {
            HttpUtil.send(exchange, 400,
                "{\"error\":" + MAPPER.writeValueAsString(
                    "aspects_enabled only applies to content_type=docs collections; '" + name
                    + "' has content_type '" + contentType + "'") + "}"); return;
        }
        int updated = repo.setCollectionAspectsEnabled(tenant, name, enabled);
        // nexus-l46pu round-2 fix (item 4, audit trail): every write is a
        // tenant-wide setting with no other durable record of who changed it
        // or when -- log it structurally so a later "why is this on/off"
        // question has an answer beyond the row's current value.
        log.info("event=collection_aspects_enabled_set tenant={} collection={} aspects_enabled={}",
            tenant, name, enabled);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(Map.of("updated", updated)));
    }

    /** The id the route boundary resolved the request's source to ({@link CollectionSelectorFilter#RESOLVED_ID}), or null for a request by label. */
    private static Long resolvedSourceId(Map<String, Object> body) {
        return body.get(CollectionSelectorFilter.RESOLVED_ID) instanceof Number n ? n.longValue() : null;
    }

    /** The id the route boundary resolved a supersede's SUCCESSOR to ({@link CollectionSelectorFilter#RESOLVED_SUCCESSOR_ID}), or null for a successor named by label. */
    private static Long resolvedSuccessorId(Map<String, Object> body) {
        return body.get(CollectionSelectorFilter.RESOLVED_SUCCESSOR_ID) instanceof Number n ? n.longValue() : null;
    }

    private void handleCollectionSupersede(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        String name        = (String) body.get("name");
        String supersededBy = (String) body.get("superseded_by");
        String supersededAt = (String) body.get("superseded_at");
        if (name == null || supersededBy == null) {
            HttpUtil.send(exchange, 400, "{\"error\":\"name and superseded_by required\"}"); return;
        }
        // nexus-g8z8n: the three preconditions the retired local implementation enforced
        // and this route had none of. A bare UPDATE replies 200 {"updated":0} for every
        // one of them, and the client discarded the count — so all three were SILENT.
        // Guarded here rather than in the repo to match the sibling verb
        // handleCollectionRename, which already carries its 404 (nexus-hz785) and 409
        // (nexus-gaou3) the same way.
        //
        // Guard 0 — a collection cannot supersede itself. The result would be a row
        // pointing at its own name: permanently excluded from collectionForTuple (which
        // skips anything with superseded_by set) with nothing to redirect to. Its sibling
        // handleCollectionRename refuses the identical old==new case for the same reason.
        Long sourceId = resolvedSourceId(body);
        Long successorId = resolvedSuccessorId(body);
        if (name.equals(supersededBy)) {
            HttpUtil.send(exchange, 400,
                "{\"error\":" + MAPPER.writeValueAsString(
                    "a collection cannot supersede itself: " + name) + "}"); return;
        }
        // Guard 1 — old_name must be registered. Superseding a name that does not exist
        // is a typo on an explicit destructive-ish action; it must fail loud, not no-op.
        // Guards 1 and 2 read the SOURCE by its label, and guard 3 the successor by its label: a request that named that end by id skips
        // them (the label's holder now may not be the row of the id), so the verb's typed by-id answer is the one given (row 16).
        Map<String, Object> oldRow = null;
        if (sourceId == null) {
            oldRow = repo.getCollection(tenant, name);
            if (oldRow == null) {
                HttpUtil.send(exchange, 404,
                    "{\"error\":" + MAPPER.writeValueAsString("collection not found: " + name) + "}"); return;
            }
        }
        // Guard 3 — superseded_by must name a registered, LIVE collection. This used to
        // be repo.collectionExists(tenant, supersededBy) — "a row exists, tombstone
        // included" — but a RETIRED target is exactly a pointer nothing can usefully
        // follow: supersede(X -> Y) where Y already has superseded_by = Z builds the
        // two-hop unaudited chain guard 2 (below) refuses from the SOURCE side. Reading
        // the row directly gives the same 404 for "unregistered" plus a distinct 409 for
        // "registered but itself retired", naming the target's own superseded_by so the
        // caller can follow the real chain instead (nexus-laa8j).
        //
        // nexus-v6za0's lesson applies here too: superseded_by alone cannot distinguish a
        // RENAME tombstone (left empty, its children already re-homed by
        // renameCollectionTxn step 3) from a SUPERSEDE tombstone (left fully populated —
        // supersedeCollection is a pure UPDATE that never touches chunks). That
        // distinction does not change the answer HERE: either shape is a target nothing
        // should chain a fresh supersede onto, so both refuse identically with this same
        // 409. (It matters only for handleCollectionRename's REVIVE decision above, which
        // asks a different question — may an EMPTY tombstone be resurrected — not "may a
        // new supersede point at this name".)
        //
        // Disposition of the handler's other collectionExists-family reads, so the next
        // reader does not have to re-derive it (1232585d shipped this one silently, which
        // is what produced this bead): the rename SOURCE guard a few lines below (nexus-
        // c29vr) and the rename TARGET guard (nexus-cecqy/nexus-v6za0) already read
        // getCollection()+superseded_by directly, not collectionExists. This was the last
        // remaining direct repo.collectionExists call in this handler.
        Map<String, Object> targetRow = successorId == null ? repo.getCollection(tenant, supersededBy) : null;
        if (successorId == null && targetRow == null) {
            HttpUtil.send(exchange, 404,
                "{\"error\":" + MAPPER.writeValueAsString(
                    "superseded_by names an unregistered collection: " + supersededBy) + "}"); return;
        }
        Object targetSupersededObj = targetRow == null ? null : targetRow.get("superseded_by");
        String targetRetiredBy = targetSupersededObj instanceof String s ? s : "";
        if (!targetRetiredBy.isEmpty()) {
            HttpUtil.send(exchange, 409,
                "{\"error\":" + MAPPER.writeValueAsString(
                    "superseded_by names a retired collection: " + supersededBy
                    + " is itself " + SuccessorWording.supersededBy(repo.liveSuccessorLabel(tenant, targetRow))
                    + "; refusing to build an unaudited two-hop chain") + "}"); return;
        }
        // Guard 2 — refuse to CHAIN a second supersession. Re-asserting the SAME target
        // is idempotent, not a chain: the canonical rename now tombstones X -> Y itself
        // (nexus-cecqy) and its caller then issues supersede(X, Y), which must succeed.
        // A DIFFERENT target would rewrite the supersession chain unaudited.
        Object current = oldRow == null ? null : oldRow.get("superseded_by");
        String currentBy = current instanceof String s ? s : "";
        if (!currentBy.isEmpty()) {
            if (!currentBy.equals(supersededBy)) {
                HttpUtil.send(exchange, 409,
                    "{\"error\":" + MAPPER.writeValueAsString(
                        "collection " + name + " is already " + SuccessorWording.supersededBy(repo.liveSuccessorLabel(tenant, oldRow))
                        + "; refusing to chain a second supersede to " + supersededBy) + "}"); return;
            }
            // Same target: the desired state already holds. Reply as though one row was
            // marked (the caller's contract is "is it superseded to Y", and its CLI gates
            // its CollectionSuperseded message on a non-zero count) but do NOT re-run the
            // UPDATE — re-stamping superseded_at would move the supersession's recorded
            // instant every time the operation is retried.
            // A successor named by id skips this label shortcut: the verb decides under the lock, by id (row 16; a source by id has no oldRow).
            if (successorId == null) {
                HttpUtil.send(exchange, 200, "{\"updated\":1}"); return;
            }
        }
        // row 16: a request by collection_id has its source read and locked by that id in the verb's own transaction (the route boundary
        // left the id it resolved in the body)
        int updated = repo.supersedeCollection(tenant, name, sourceId, supersededBy, successorId,
            supersededAt != null ? supersededAt : "");
        if (updated == 0) {
            // The UPDATE carries guard 2's precondition in its WHERE, so zero rows here
            // means the row we just read has already changed. That precondition rules out
            // exactly ONE cause — a concurrent supersede to a DIFFERENT target — but it is
            // not the only way to get zero. POST /collections/delete hard-deletes the
            // registry row, and a concurrent delete between guard 1's read and this UPDATE
            // also matches nothing, where the correct answer is 404 (the row is gone), not
            // a 409 naming a supersession that never happened (nexus-0svvu). Asserting a
            // specific cause the code did not observe is the same honesty failure these
            // comments criticise elsewhere — so ask, rather than assert.
            Map<String, Object> recheck = repo.getCollection(tenant, name);
            if (recheck == null) {
                HttpUtil.send(exchange, 404,
                    "{\"error\":" + MAPPER.writeValueAsString(
                        "collection not found: " + name) + "}"); return;
            }
            HttpUtil.send(exchange, 409,
                "{\"error\":" + MAPPER.writeValueAsString(SuccessorWording.concurrentSupersede(
                    name, repo.liveSuccessorLabel(tenant, recheck), supersededBy)) + "}"); return;
        }
        HttpUtil.send(exchange, 200, "{\"updated\":" + updated + "}");
    }

    /**
     * POST /v1/catalog/collections/rehome — ONE bounded, committed batch of a
     * collection re-home (nexus-wsx4l). The caller loops on {@code remaining_rows}.
     *
     * <p>Deliberately NOT idempotent-by-token and deliberately NOT a whole-collection
     * verb: each call is one transaction, so a client disconnect keeps the batches
     * that committed, and re-reading {@code remaining_rows} on the next call IS the
     * progress check. See {@link CatalogRepository#rehomeCollectionBatch} for why
     * neither rename branch can do this and why the batch unit is a shared-chash
     * component rather than a document.
     */
    private void handleCollectionRehome(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        String source = body.get("source") instanceof String s ? s : null;
        String target = body.get("target") instanceof String s ? s : null;
        if (source == null || target == null) {
            HttpUtil.send(exchange, 400, "{\"error\":\"source/target required\"}"); return;
        }
        // EXPECT NOT TO SEE THIS RESPONSE. A real re-home measured 169 s on a PITR
        // fork of production against an edge read deadline of about 30 s, so the
        // caller is cut long before the work ends. The engine finishes and commits
        // anyway (proven on this handler by CatalogHandlerRehomeTest#
        // clientCutMidRequest_transactionStillCommits); the caller then polls
        // /collections/rehome/status. This body is the fast-path courtesy for a
        // small collection, never the contract.
        // nexus-wbfpw.71: refused on a quarantine collection (CatalogRepository.rehomeCollection holds the
        // same guard; here it answers 400 ahead of the rehome verb's own 409s).
        // RDR-229 P2.5: each end by its row; a row-less target by its prefix.
        repo.requireNotQuarantine(tenant, "rehome", source);
        repo.requireNotQuarantine(tenant, "rehome", target);
        var r = repo.rehomeCollection(tenant, source, target);
        Map<String, Object> out = new java.util.LinkedHashMap<>();
        out.put("moved_chunks", r.movedChunks());
        out.put("moved_documents", r.movedDocuments());
        out.put("moved_by_table", r.movedByTable());
        out.put("left_behind_by_table", r.leftBehindByTable());
        putStatus(out, r.status());
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(out));
    }

    /**
     * POST /v1/catalog/collections/rehome/status — what still names the source.
     *
     * <p>The pollable half of the re-home, and the half a caller actually reads: the
     * submit above is cut by the edge long before it returns. Cheap by construction —
     * one count per collection-scoped table, no writes, no locks.
     */
    private void handleCollectionRehomeStatus(HttpExchange exchange, String tenant, String method)
            throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        String source = body.get("source") instanceof String s ? s : null;
        if (source == null) {
            HttpUtil.send(exchange, 400, "{\"error\":\"source required\"}"); return;
        }
        // `target` is OPTIONAL but wanted: whether a row is STUCK is a question
        // about what is already at the target, so without it this can only
        // report what is left, not what is movable, and `done` degrades to
        // remaining_rows == 0 -- the unreachable terminator this pair of fields
        // exists to fix. A poller that knows its target should always pass it.
        String target = body.get("target") instanceof String s ? s : null;
        Map<String, Object> out = new java.util.LinkedHashMap<>();
        putStatus(out, repo.rehomeStatus(tenant, source, target));
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(out));
    }

    /** One rendering of {@link CatalogRepository.RehomeStatus}, so submit and poll cannot drift. */
    private static void putStatus(Map<String, Object> out, CatalogRepository.RehomeStatus s) {
        out.put("remaining_chunks", s.remainingChunks());
        out.put("remaining_documents", s.remainingDocuments());
        out.put("remaining_rows", s.remainingRows());
        // What is still MOVABLE, which is what `done` keys on. It differs from
        // remaining_rows exactly when merge-and-report has parked colliding
        // rows at the source; those are finished business, not pending work.
        out.put("remaining_movable_rows", s.remainingMovableRows());
        out.put("remaining_by_table", s.remainingByTable());
        out.put("done", s.done());
    }

    /**
     * nexus-sis0m.3: {@code body[key]} when present; {@code null} when absent. A present value
     * that is not a non-blank string is an {@link IllegalArgumentException}, which the route's
     * catch answers with 400 naming the key.
     */
    private static String optionalNonBlank(Map<String, Object> body, String key) {
        if (!body.containsKey(key) || body.get(key) == null) {
            return null;
        }
        if (body.get(key) instanceof String v && !v.isBlank()) {
            return v;
        }
        throw new IllegalArgumentException(key + " must be a non-blank string when present");
    }

    private void handleCollectionRename(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        // Accept both old_name/new_name (canonical) and old/new (HttpCatalogClient compat)
        String oldName = body.get("old_name") instanceof String s ? s : (String) body.get("old");
        String newName = body.get("new_name") instanceof String s ? s : (String) body.get("new");
        if (oldName == null || newName == null) {
            HttpUtil.send(exchange, 400, "{\"error\":\"old_name/new_name (or old/new) required\"}"); return;
        }
        // RDR-229 P3.6: a NEW rename target is a user-supplied label, so the label rule applies (a 400 through the
        // route's IllegalArgumentException arm). A target row that already exists, a tombstone a past rename left,
        // keeps its label whatever it is, so renaming back onto it (the undo) is not refused. A NUL is refused first
        // of all, before the first read: bound into a lookup it would be a database error, not a 400. A quarantine-
        // label is a legal label, so the quarantine refusal that follows still answers for it.
        CollectionLabel.requireStorable(newName);
        if (!repo.collectionExists(tenant, newName)) {
            CollectionLabel.validateUserLabel(newName);
        }
        // nexus-wbfpw.71: refused on a quarantine collection, source or target, before any other check can
        // answer with a different status. CatalogRepository.renameCollection carries the same guard.
        repo.requireNotQuarantine(tenant, "rename", oldName);
        repo.requireNotQuarantine(tenant, "rename", newName);
        // nexus-sis0m.3: optional attributes for the new row, derived by the client from the
        // new name (the engine does not parse names, RDR-204). Absent keeps the source's;
        // present must be a non-blank string.
        String newContentType = optionalNonBlank(body, "content_type");
        String newOwnerId = optionalNonBlank(body, "owner_id");
        // nexus-ucagi: the model token the client read off the new name. A rename keeps the source
        // row's embedding_model, so a token that differs is refused 409 collection_model_mismatch
        // inside the rename transaction (nothing written). The engine does not parse names (RDR-204),
        // so the token is the client's, like content_type and owner_id above. Absent -- an older
        // client, or a legacy new name with no token -- skips the check; present must be non-blank.
        String newNameEmbeddingModel = optionalNonBlank(body, "embedding_model");
        // Guard 0 (nexus-mxzxs) — old == new. Mirrors handleCollectionSupersede's guard 0,
        // whose comment already claimed this verb refused the case. That was only ever
        // INCIDENTALLY true: collectionExists(newName) was true when newName == oldName, so
        // the collision guard caught it. Widening that guard to liveCollectionExists
        // (nexus-u4e20) removed the cover for tombstones, and X->X onto a tombstoned X would
        // revive it in step 1 and then have step 3 stamp superseded_by = X ON X — the
        // self-superseded row guard 0 calls fatal.
        if (oldName.equals(newName)) {
            HttpUtil.send(exchange, 400,
                "{\"error\":" + MAPPER.writeValueAsString(
                    "a collection cannot be renamed to itself: " + oldName) + "}"); return;
        }
        // nexus-hz785: a rename of an unregistered collection used to return 200 with all-zero
        // counts (insert-select copies 0 rows, every child UPDATE touches 0) — a silent no-op on
        // a typo. Fail loud with a legible 404 instead.
        //
        // ONE tri-state read per name (nexus-u4e20 review): absent / retired / live. The
        // separate collectionExists + liveCollectionExists calls this replaces were two
        // connections and two snapshots that could disagree under concurrency, and reading
        // superseded_by directly is what makes the identity check below possible at all.
        Map<String, Object> srcRow = repo.getCollection(tenant, oldName);
        if (srcRow == null) {
            HttpUtil.send(exchange, 404,
                "{\"error\":" + MAPPER.writeValueAsString("collection not found: " + oldName) + "}"); return;
        }
        // nexus-c29vr — the SOURCE must be live. renameCollectionTxn step 1's INSERT copies
        // superseded_by/at from the source row, so renaming a RETIRED X onto a free name Y
        // gives Y superseded_by = X's target: born dead, permanently invisible to
        // collectionForTuple, with all of X's data re-homed onto it. The repo-side select-list
        // now clears those columns explicitly, but the request is still meaningless — refuse
        // it here and name the remedy rather than silently reviving a retired collection under
        // a new name. (The engine must not depend on which CLI verb the operator typed:
        // rename_collection_cmd checks superseded_by, rename_collection_data_plane — the
        // unattended indexer path — checks only T3 chunk presence.)
        String srcSuperseded = (String) srcRow.get("superseded_by");
        if (srcSuperseded != null && !srcSuperseded.isEmpty()) {
            Optional<String> srcLive = repo.liveSuccessorLabel(tenant, srcRow);
            HttpUtil.send(exchange, 409,
                "{\"error\":" + MAPPER.writeValueAsString("source collection " + oldName
                    + " is retired (" + SuccessorWording.retiredBecause(srcLive) + "); renaming it would carry the "
                    + "supersession onto the new name. "
                    + srcLive.map(l -> "Rename " + l + " instead, or clear the supersession first.")
                        .orElse("It has no successor to rename instead; clear the supersession first.")) + "}"); return;
        }
        // nexus-gaou3: a rename onto a LIVE collection is a collision: fail loud with 409. The
        // RDR-162 cross_model flag that opted into a documents-only COPY repoint is gone
        // (nexus-avjrb): no released client sends it on a production path, and a body that still
        // carries it gets this same 409.
        Map<String, Object> tgtRow = repo.getCollection(tenant, newName);
        String tgtSuperseded = tgtRow == null ? null : (String) tgtRow.get("superseded_by");
        boolean tgtRetired = tgtRow != null && tgtSuperseded != null && !tgtSuperseded.isEmpty();
        boolean tgtLive = tgtRow != null && !tgtRetired;
        // nexus-cecqy: LIVE, not merely present. A rename now retires the old name as a
        // superseded tombstone, so "a row exists at newName" stopped meaning "the name is
        // taken". This guard used collectionExists (any row) while renameCollection selects
        // its branch on a LIVE target, and the disagreement made undoing a rename
        // impossible over HTTP: rename X->Y, then rename Y->X, and the tombstone left at X
        // by the first call 409'd the second.
        if (tgtLive) {
            HttpUtil.send(exchange, 409,
                "{\"error\":" + MAPPER.writeValueAsString("target collection already exists: " + newName) + "}");
            return;
        }
        // nexus-v6za0 — NOT every tombstone is empty, and only ONE kind may be revived.
        // A tombstone has two provenances:
        //   (a) renameCollectionTxn step 3 leaves an EMPTY one (children re-homed first).
        //       superseded_by names the collection they moved to, so on the undo it equals
        //       oldName. This is the round trip nexus-u4e20 exists to restore.
        //   (b) POST /collections/supersede leaves a FULLY POPULATED one — supersedeCollection
        //       is a pure UPDATE that never touches chunks, and a model migration keeps all
        //       its data until an explicit later purge.
        // Reviving (b) runs the canonical FULL-REHOME: step 1's upsert overwrites the target's
        // embedding_model/owner/content_type with the source's and clears its superseded_by
        // (erasing the chain unaudited), then step 2 re-homes the source's chunks ON TOP of the
        // target's existing rows — two collections merged under one name, across two vector
        // spaces. Gate the revive on the tombstone's IDENTITY, not merely its non-liveness.
        if (tgtRetired) {
            // TWO conditions, and the EMPTINESS one is the load-bearing half.
            //
            // Identity alone was the 351874c5 fix and it was WRONG: superseded_by is written
            // identically by renameCollectionTxn step 3 and by supersedeCollection, so it
            // discriminates DIRECTION, not PROVENANCE. supersede(X->Y) then rename(Y->X)
            // identity-matches, and X is fully populated because supersede is a pure UPDATE —
            // the canonical branch then merges two collections. Proven with a probe: expected
            // 409, got 200. That is the same class as the liveness proxy it replaced.
            //
            // So ask the data. Emptiness is what the canonical branch actually requires, since
            // step 1 revives the row and step 2 re-homes the source's children on top of
            // whatever is there. Identity is kept as the second condition because reviving a
            // tombstone that points somewhere ELSE would erase an audit pointer even when no
            // data is at risk — the unaudited chain rewrite handleCollectionSupersede guard 2
            // refuses. Both must hold; the message names which one failed.
            boolean identityOk = oldName.equals(tgtSuperseded);
            // nexus-34wrg option (c): name WHICH table blocked so an operator can tell an
            // audit breadcrumb (relevance_log/search_telemetry/hook_failures/gc_audit) from
            // real data, rather than being told to "purge" a collection that already holds
            // nothing.
            var blocker = repo.blockingTable(tenant, newName);
            boolean empty = blocker.isEmpty();
            if (!identityOk || !empty) {
                Optional<String> tgtSuccessor = repo.liveSuccessorLabel(tenant, tgtRow);
                HttpUtil.send(exchange, 409,
                    "{\"error\":" + MAPPER.writeValueAsString("target collection " + newName
                        + " is retired (" + SuccessorWording.retiredBecause(tgtSuccessor) + ") and cannot be revived by "
                        + "this rename: "
                        + (!empty
                            ? "it still holds " + blocker.get().describe() + ", so renaming onto it "
                              + "would merge two collections. Purge or restore it first."
                            : "it was retired " + tgtSuccessor.map(l -> "in favour of " + l).orElse("with no live successor") + ", not of " + oldName
                              + ", so reviving it here would erase that supersession unaudited. "
                              + "Unwind the rename chain one hop at a time.")) + "}"); return;
            }
        }
        // nexus-2sovp: thread OUR observation of the target's superseded_by into the
        // transaction's additive identity belt, rather than let the txn re-derive it —
        // "the caller's observation is what's verified". tgtSuperseded is null when the
        // target was absent at this read (nothing to verify) and the txn's belt is inert
        // whenever the target turns out live or absent anyway; it only compares when the
        // target is STILL a non-live tombstone at commit time, same as this handler's own
        // identityOk/empty gate above.
        var renamed = repo.renameCollectionOutcome(tenant, oldName, newName, resolvedSourceId(body), tgtSuperseded,
            newContentType, newOwnerId, newNameEmbeddingModel);
        // RDR-229 P3.5a: the renamed row, for the client to rebind from (residual S-7): the new label, its id and whether
        // ids survive a rename here, with the catalog epoch an id cache keys on. The key is omitted, never null, when the
        // engine role cannot read the cluster.
        Map<String, Object> answer = new LinkedHashMap<>();
        answer.put("renamed", renamed.counts());
        answer.put("name", newName);
        if (renamed.collectionId() > 0) {
            answer.put("collection_id", renamed.collectionId());
        }
        answer.put("ids_stable", renamed.idsStable());
        if (renamed.catalogEpoch() != null) {
            answer.put("catalog_epoch", renamed.catalogEpoch());
        }
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(answer));
    }

    /**
     * RDR-164 P2: atomically delete a collection and all its in-Postgres derived state.
     * Returns per-table deleted-row counts so the client can preserve its CascadeCounts
     * contract. {@code pipeline.db} and local-mode cascades remain client-side.
     *
     * <p>Body: {@code name} (or {@code collection}), optional {@code keep_quarantine} (boolean, default false).
     * The response's {@code deleted} map carries {@code quarantine_chunks}: the origin's rows taken from its
     * quarantine siblings, or, for a {@code quarantine-*} name, the rows that collection held.
     */
    private void handleCollectionDelete(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        // Accept both "name" (canonical) and "collection" (client compat).
        String name = body.get("name") instanceof String s ? s : (String) body.get("collection");
        if (name == null || name.isBlank()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"name (or collection) required\"}"); return;
        }
        // keep_quarantine (nexus-wbfpw.71, additive): true leaves the origin's rows in its quarantine siblings,
        // for a caller that re-registers the same name at once (reindex). Absent or any non-true value is the
        // default, so an older client gets today's behaviour. A PRESENT value that is not a JSON boolean (the
        // string "true", a number) is refused: silently taking the destructive default would delete rows the
        // caller meant to keep.
        Object keepRaw = body.get("keep_quarantine");
        if (keepRaw != null && !(keepRaw instanceof Boolean)) {
            HttpUtil.send(exchange, 400, "{\"error\":\"keep_quarantine must be a JSON boolean\"}"); return;
        }
        // RDR-229 P3.5a: by label or by collection_id (the route boundary replaced an id with its label and, here only, left the
        // id it resolved in the body); the refusals and the 200's collection_id and name are CollectionDeleteRoute's.
        CollectionDeleteRoute.handle(exchange, tenant, repo, name, Boolean.TRUE.equals(keepRaw),
            body.get(CollectionSelectorFilter.RESOLVED_ID));
    }

    private void handleCollectionForTuple(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        String contentType    = queryParam(exchange, "content_type");
        String ownerId        = queryParam(exchange, "owner_id");
        String embeddingModel = queryParam(exchange, "embedding_model");
        if (contentType == null || ownerId == null || embeddingModel == null) {
            HttpUtil.send(exchange, 400, "{\"error\":\"content_type, owner_id, embedding_model required\"}"); return;
        }
        var coll = repo.collectionForTuple(tenant, contentType, ownerId, embeddingModel);
        if (coll == null) { HttpUtil.send(exchange, 404, "{\"error\":\"not found\"}"); return; }
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(coll));
    }

    /**
     * GET /v1/catalog/collections/health?collection=X — nexus-dsu5z.
     *
     * <p>Returns {@code {last_indexed, orphan_count}} for the given
     * physical_collection.  {@code last_indexed} is MAX(indexed_at) over
     * documents in the collection (null when no documents found).
     * {@code orphan_count} is the count of documents with no incoming link.
     *
     * <p>Both fields are tenant-scoped (RLS via TenantScope).  Unknown
     * collections return {@code {last_indexed: null, orphan_count: 0}}.
     */
    private void handleCollectionHealth(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        String collection = queryParam(exchange, "collection");
        if (collection == null || collection.isBlank()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"collection query param required\"}"); return;
        }
        var result = repo.collectionHealthMeta(tenant, collection);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(result));
    }

    // ══════════════════════════════════════════════════════════════════════════
    // ETL IMPORTS
    // ══════════════════════════════════════════════════════════════════════════

    private void handleImportOwner(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        if (requireNonEmptyImportBody(exchange, body)) return;
        List<Map<String, Object>> rows = body.containsKey("rows")
            ? castRows(body.get("rows"))
            : List.of(body);
        // nexus-v3w9n Amendment 2: the ETL import path is the "+ any import
        // route carrying tumbler_prefix" case named in the design of record —
        // an explicit tumbler_prefix here is just as much an external producer
        // as /owners/upsert. ALL-OR-NOTHING: every row is validated before the
        // single batch repository call below, so one bad row anywhere refuses
        // the whole import with zero partial writes.
        for (Map<String, Object> row : rows) {
            if (rejectIfBadOwnerPrefix(exchange, (String) row.get("tumbler_prefix"))) return;
        }
        repo.importOwnersBatch(tenant, rows);
        HttpUtil.send(exchange, 200, "{\"imported\":" + rows.size() + "}");
    }

    private void handleImportDocument(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        if (requireNonEmptyImportBody(exchange, body)) return;
        List<Map<String, Object>> rows = body.containsKey("rows")
            ? castRows(body.get("rows"))
            : List.of(body);
        // nexus-v3w9n Amendment 2 fix round 1 (substantive-critic ship-blocker):
        // this route writes an explicit per-row "tumbler" verbatim, exactly the
        // legacy /register document-half shape that produced the 1.1/1.2 phantom
        // rows the bead exists to fix — it was missing from every enumeration of
        // validated routes. ALL-OR-NOTHING: every row is validated before the
        // single batch repository call, so one bad row anywhere in the batch
        // refuses the whole import with zero partial writes (same invariant as
        // handleImportOwner / handleRegisterMany below).
        for (Map<String, Object> row : rows) {
            if (rejectIfBadDocumentTumbler(exchange, (String) row.get("tumbler"))) return;
        }
        repo.importDocumentsBatch(tenant, rows);
        HttpUtil.send(exchange, 200, "{\"imported\":" + rows.size() + "}");
    }

    private void handleImportLink(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        if (requireNonEmptyImportBody(exchange, body)) return;
        List<Map<String, Object>> rows = body.containsKey("rows")
            ? castRows(body.get("rows"))
            : List.of(body);
        try {
            repo.importLinksBatch(tenant, rows);
        } catch (CatalogRepository.DanglingEndpointException e) {
            // nexus-tk070.p1 review fix 1 (RDR-194 § D2): SAME wire shape as
            // handleLink's dangling_endpoint 400 — without this local catch
            // the exception (an IllegalArgumentException) would still reach
            // the outer dispatch ladder's generic `catch (IllegalArgumentException)`
            // and produce a 400, but WITHOUT the machine-readable `code`/`missing`
            // fields ETL callers key on.
            Map<String, Object> payload = new LinkedHashMap<>();
            payload.put("error", e.getMessage());
            payload.put("code", "dangling_endpoint");
            payload.put("missing", e.missing());
            HttpUtil.send(exchange, 400, MAPPER.writeValueAsString(payload));
            return;
        }
        HttpUtil.send(exchange, 200, "{\"imported\":" + rows.size() + "}");
    }

    private void handleImportChunk(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        String docId = (String) body.get("doc_id");
        if (docId == null || docId.isBlank()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"'doc_id' required\"}"); return;
        }
        // RDR-191 (Hal ruling 2026-08-12): this writes the same
        // catalog_document_chunks manifest table as /manifest/write et al.,
        // so it carries the SAME caller-supplied-collection discipline.
        String collection = requireCollection(exchange, body);
        if (collection == null) return;
        // nexus-e0hd2 (critique seam): same table + same bare-chash extraction
        // as the manifest writes — same boundary treatment.
        List<Map<String, Object>> rows = strictRows(body.get("rows"));
        requireCanonicalChashes(rows);
        repo.importChunksBatch(tenant, docId, collection, rows);
        HttpUtil.send(exchange, 200, "{\"imported\":" + rows.size() + "}");
    }

    private void handleImportCollection(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        if (requireNonEmptyImportBody(exchange, body)) return;
        List<Map<String, Object>> rows = body.containsKey("rows")
            ? castRows(body.get("rows"))
            : List.of(body);
        var result = repo.importCollectionsBatchReport(tenant, rows);
        // RDR-229 P2.5: state_corrected (additive) names the new rows imported as quarantine although they carried
        // live (CollectionRegistration#stateCorrectedOnImport); an older engine omits it, which reads as none.
        Map<String, Object> out = new java.util.LinkedHashMap<>();
        out.put("imported", result.imported());
        out.put("state_corrected", result.stateCorrected());
        // RDR-229 P3.6 and item 10 (additive): the rows whose label the rule refused, each {name, rule, reason}; the
        // rest of the batch imported. An older engine omits it, which reads as none.
        out.put("refused", result.refused());
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(out));
    }

    /**
     * nexus-zbci5 (GH conexus-tsye): an empty request body previously fell
     * through to {@code rows = List.of(body)} — a ONE-element list containing
     * an EMPTY map — which then failed deep inside the repo batch-import
     * (uncaught, surfaced as a generic 500). A batch import with zero content
     * is always a client error; fail loud with a clean 400 before ever
     * reaching the repo. Returns {@code true} (caller must return) if the
     * response was already sent.
     */
    private boolean requireNonEmptyImportBody(HttpExchange exchange, Map<String, Object> body) throws IOException {
        if (body.isEmpty()) {
            HttpUtil.send(exchange, 400,
                "{\"error\":\"request body required: either {\\\"rows\\\": [...]} or a single row object\"}");
            return true;
        }
        return false;
    }

    // ══════════════════════════════════════════════════════════════════════════
    // SERVER-SIDE TUMBLER ASSIGNMENT
    // ══════════════════════════════════════════════════════════════════════════

    /**
     * POST /v1/catalog/doc/register — assign a new tumbler and register the document.
     *
     * <p>Body: {"owner_prefix": "1.1", "title": "...", "content_type": "paper", ...}
     * Response: {"tumbler": "1.1.3", "created": true}
     *
     * <p>Uses SELECT ... FOR UPDATE on catalog_owners.next_seq to atomically claim
     * the next sequence number. {@code created} (nexus-vfef0, additive) is {@code
     * true} only when THIS call's INSERT minted the row; {@code false} for an
     * idempotency-leg hit or a concurrent first-put race loser — see {@link
     * CatalogRepository.RegisterOutcome}.
     */
    private void handleDocRegister(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        String ownerPrefix = (String) body.get("owner_prefix");
        if (ownerPrefix == null || ownerPrefix.isBlank()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"'owner_prefix' required\"}"); return;
        }
        // nexus-v3w9n Amendment 2: owner_prefix is ALWAYS an explicit,
        // required, externally-supplied prefix on this route (never the
        // owners/upsert auto-mint path), so it is validated unconditionally;
        // an explicit "tumbler" in the body is optional (the mint path
        // ignores it) but validated too when present.
        if (rejectIfBadOwnerPrefix(exchange, ownerPrefix)) return;
        if (rejectIfBadDocumentTumbler(exchange, (String) body.get("tumbler"))) return;
        var outcome = repo.registerDocumentWithOutcome(tenant, ownerPrefix, body);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(
            Map.of("tumbler", outcome.tumbler(), "created", outcome.created())));
    }

    /**
     * POST /v1/catalog/doc/register_many — batch-register N documents under one owner
     * in a single transaction, returning their tumblers in INPUT ORDER (nexus-9dvqy,
     * duoak.11 sink #2).
     *
     * <p>Body: {"owner_prefix": "1.1", "docs": [{"title": ..., "file_path": ...}, ...]}
     * Response: {"tumblers": ["1.1.3", "1.1.4", ...], "created": [true, false, ...]}
     * (both aligned 1:1 with docs)
     *
     * <p>Existing (idempotent) docs return their current tumbler and consume no
     * sequence number; only new docs draw from the contiguous block claimed under
     * one owner-row FOR UPDATE lock. Capped at {@value #MAX_BATCH_DOC_IDS} rows to
     * stay under PostgreSQL's 32767-parameter Bind limit (~24 cols/row). {@code
     * created} (nexus-vfef0, additive) mirrors the single-doc route's signal
     * per entry — see {@link CatalogRepository.RegisterOutcome}.
     */
    @SuppressWarnings("unchecked")
    private void handleRegisterMany(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        String ownerPrefix = (String) body.get("owner_prefix");
        if (ownerPrefix == null || ownerPrefix.isBlank()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"'owner_prefix' required\"}"); return;
        }
        Object raw = body.get("docs");
        List<Map<String, Object>> docs = raw instanceof List<?> l
            ? l.stream().filter(o -> o instanceof Map<?, ?>).map(o -> (Map<String, Object>) o).toList()
            : List.of();
        if (docs.size() > MAX_BATCH_DOC_IDS) {
            HttpUtil.send(exchange, 400, "{\"error\":\"too many docs (max "
                + MAX_BATCH_DOC_IDS + ")\"}"); return;
        }
        // nexus-v3w9n Amendment 2: same validation as the single-doc route —
        // owner_prefix unconditionally, each doc's optional explicit
        // "tumbler" when present. ALL-OR-NOTHING: every doc is validated
        // before the single batch repository call below, so one bad doc
        // anywhere in the batch refuses the whole call with zero partial
        // writes.
        if (rejectIfBadOwnerPrefix(exchange, ownerPrefix)) return;
        for (Map<String, Object> doc : docs) {
            if (rejectIfBadDocumentTumbler(exchange, (String) doc.get("tumbler"))) return;
        }
        var outcomes = repo.registerDocumentManyWithOutcome(tenant, ownerPrefix, docs);
        List<String> tumblers = outcomes.stream()
            .map(CatalogRepository.RegisterOutcome::tumbler).toList();
        List<Boolean> created = outcomes.stream()
            .map(CatalogRepository.RegisterOutcome::created).toList();
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(
            Map.of("tumblers", tumblers, "created", created)));
    }

    /**
     * POST /v1/catalog/doc/resolve_or_register (RDR-193 Part A1) — resolve a document by {@code (owner, source_uri)}
     * or register it, in one request.
     *
     * <p>Body: {@code {owner_name | curator, source_uri | file_path, title, year?, title_fallback?, source_mtime?,
     * content_type?, physical_collection?, sensitive?}}. {@code sensitive} is a boolean (a non-boolean is a 400): a new
     * row is born flagged and audited, a row that is found keeps its sensitivity. Response: {@code {tumbler, created}},
     * or {@code {tumbler, foreign_owner: true}} for a source_uri another owner holds (not adopted, not written). The rules are on
     * {@link CatalogRepository#resolveOrRegister}.
     */
    private void handleResolveOrRegister(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        var outcome = repo.resolveOrRegister(tenant, readBody(exchange));
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("tumbler", outcome.tumbler());
        if (outcome.foreignOwner()) {
            out.put("foreign_owner", true);
        } else {
            out.put("created", outcome.created());
        }
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(out));
    }

    // ══════════════════════════════════════════════════════════════════════════
    // RECONCILE (RDR-193 Part C, nexus-u5m5g.3): stage landing rows, commit as a job, poll the job
    // ══════════════════════════════════════════════════════════════════════════

    /** The path prefix of the poll route, {@code GET /v1/catalog/reconcile/{job_id}}. */
    private static final String RECONCILE_POLL_PREFIX = "/reconcile/";

    private static String stringOrNull(Object v) {
        return v instanceof String s ? s : null;
    }

    /**
     * POST /v1/catalog/reconcile/stage — one page of a run's landing rows.
     *
     * <p>Body: {@code {owner, run_id, walk, expected_rows, rows[<=1000]}}; {@code walk} and {@code expected_rows}
     * must match the run header on every later page. Response: {@code {staged}}. A duplicate {@code file_path} is a 400
     * naming it. Stale runs of the tenant are reaped first.
     */
    @SuppressWarnings("unchecked")
    private void handleReconcileStage(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        // the owner names the address the commit mints documents under: grammar first, before any row is read
        if (rejectIfBadOwnerPrefix(exchange, stringOrNull(body.get("owner")), "owner")) return;
        if (!(body.get("rows") instanceof List<?> raw)) {
            throw new IllegalArgumentException("'rows' must be a list");
        }
        if (raw.size() > MAX_BATCH_DOC_IDS) {
            HttpUtil.send(exchange, 400, "{\"error\":\"too many rows (max " + MAX_BATCH_DOC_IDS + ")\"}"); return;
        }
        List<Map<String, Object>> rows = new ArrayList<>(raw.size());
        for (Object o : raw) {
            if (!(o instanceof Map<?, ?> m)) throw new IllegalArgumentException("every row must be an object");
            rows.add((Map<String, Object>) m);
        }
        // an int, not a long narrowed to one: 4294967297 would wrap to 1 and pass the header's count check
        if (!(body.get("expected_rows") instanceof Integer expected)) {
            throw new IllegalArgumentException("'expected_rows' must be a whole number in the range of a 32-bit integer");
        }
        int staged;
        try {
            staged = repo.reconcileStage(tenant, stringOrNull(body.get("owner")), stringOrNull(body.get("run_id")),
                stringOrNull(body.get("walk")), expected, rows);
        } catch (CatalogRepository.ReconcileRunBusyException busy) {
            Map<String, Object> err = new LinkedHashMap<>();
            err.put("error", busy.getMessage());
            err.put("reason", "commit_in_progress");
            HttpUtil.send(exchange, 409, MAPPER.writeValueAsString(err)); return;
        }
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(Map.of("staged", staged)));
    }

    /**
     * POST /v1/catalog/reconcile/commit — commit a staged run as a background job.
     *
     * <p>Body: {@code {owner, run_id}}. 202 {@code {job_id}}. The job is scoped to the tenant and the owner, with the
     * run id as its fingerprint: the same run while its commit runs is handed the running job; another run of the
     * owner is a 409 naming it; a full registry is a 503. The job asks {@code stopReason()} before the commit
     * statement, and the statement runs under a timeout no longer than the registry's job cap, because that cap
     * interrupts nothing inside the database.
     */
    private void handleReconcileCommit(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        String owner = stringOrNull(body.get("owner"));
        String runId = stringOrNull(body.get("run_id"));
        if (owner == null || owner.isBlank()) throw new IllegalArgumentException("'owner' must be non-blank");
        if (runId == null || runId.isBlank()) throw new IllegalArgumentException("'run_id' must be non-blank");
        // before the registry check and before any job: the commit lazily creates the owner row named by this string
        if (rejectIfBadOwnerPrefix(exchange, owner, "owner")) return;
        if (reconcileJobs == null) {
            HttpUtil.send(exchange, 503, "{\"error\":\"the reconcile job registry is not available\"}"); return;
        }
        EngineJobs.Started<Void> started;
        try {
            started = reconcileJobs.start(tenant, owner, runId,
                (job, stage) -> coverage.dropAfter(tenant, () -> runReconcileCommit(tenant, owner, runId, job, stage)));
        } catch (EngineJobs.Conflict c) {
            exchange.getResponseHeaders().set("Cache-Control", "no-store");
            Map<String, Object> err = new LinkedHashMap<>();
            err.put("error", c.getMessage());
            err.put("job_id", c.jobId());
            HttpUtil.send(exchange, 409, MAPPER.writeValueAsString(err)); return;
        } catch (EngineJobs.Busy b) {
            exchange.getResponseHeaders().set("Cache-Control", "no-store");
            HttpUtil.send(exchange, 503, "{\"error\":" + MAPPER.writeValueAsString(b.getMessage()) + "}"); return;
        }
        exchange.getResponseHeaders().set("Cache-Control", "no-store");
        HttpUtil.send(exchange, 202, MAPPER.writeValueAsString(Map.of("job_id", started.job().id())));
    }

    /**
     * The work of one commit job. A failure the commit names (the function's {@code run_not_found},
     * {@code incomplete_stage}, a row's own file_path) or the statement timeout ends the job failed with that text;
     * anything else is the registry's generic failure, which never carries a message.
     */
    private EngineJobs.Outcome runReconcileCommit(String tenant, String owner, String runId,
                                                  EngineJobs.Job<Void> job, java.util.function.Consumer<String> stage) {
        stage.accept("committing");
        String stop = job.stopReason();
        if (stop != null) {
            return reconcileFailure(500, "job_stopped", "the commit did not start: the job was stopped (" + stop
                + "); the run is still staged, so submit the commit again");
        }
        try {
            return new EngineJobs.Outcome(200, repo.reconcileCommit(tenant, owner, runId, reconcileStatementTimeout));
        } catch (CatalogRepository.ReconcileCommitException e) {
            // A transient database error (deadlock, serialization failure, lock not available) is retryable, so it is
            // a 503 like the registry's own busy answer, not the 422 of a commit that will fail the same way again; the poll
            // carries it as http_status.
            int status = TRANSIENT_DB_ERROR.equals(e.code()) ? 503 : 422;
            return reconcileFailure(status, e.code(), e.getMessage());
        } catch (org.jooq.exception.DataAccessException e) {
            if ("57014".equals(sqlStateOf(e))) {
                return reconcileFailure(500, "commit_timeout", "the commit ran past its statement timeout of "
                    + reconcileStatementTimeout.toSeconds() + " s and was cancelled; nothing was written and the run is "
                    + "still staged, so submit the commit again");
            }
            throw e;
        }
    }

    /** The commit's code for a deadlock, serialization failure or lock not available: retryable, never a file's fault. */
    static final String TRANSIENT_DB_ERROR = "transient_db_error";

    private static EngineJobs.Outcome reconcileFailure(int status, String reason, String error) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("error", error);
        body.put("reason", reason);
        return new EngineJobs.Outcome(status, body);
    }

    private static String sqlStateOf(Throwable e) {
        for (Throwable t = e; t != null; t = t.getCause()) {
            if (t instanceof java.sql.SQLException se && se.getSQLState() != null) return se.getSQLState();
        }
        return null;
    }

    /**
     * GET /v1/catalog/reconcile/{job_id} — {@code {status: running}}, or {@code {status: succeeded, outcome,
     * http_status}}, or {@code {status: failed, error, reason, http_status}}. The poll itself answers 200 whatever the
     * job's end; {@code http_status} is the status the commit ended with, the chunk-keys poll's field of the same name:
     * 503 with reason {@code transient_db_error} for a deadlock, serialization failure or lock wait that ran out (nothing
     * was written, the run is still staged, the caller may submit the commit again), 422 for a failure the commit names,
     * 500 for a stopped or timed-out job. 404 for an id the engine does not hold (never started, expired, lost
     * with a restart) and for another tenant's id alike: the poll looks the id up for the caller's tenant only.
     */
    private void handleReconcilePoll(HttpExchange exchange, String tenant, String method, String jobId)
            throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        if (reconcileJobs == null) {
            HttpUtil.send(exchange, 503, "{\"error\":\"the reconcile job registry is not available\"}"); return;
        }
        exchange.getResponseHeaders().set("Cache-Control", "no-store");
        EngineJobs.Job<Void> job = jobId.isEmpty() || jobId.indexOf('/') >= 0 ? null : reconcileJobs.find(jobId, tenant);
        if (job == null) {
            HttpUtil.send(exchange, 404, "{\"error\":\"no such reconcile job\"}"); return;
        }
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("job_id", job.id());
        switch (job.state()) {
            case RUNNING -> {
                out.put("status", "running");
                out.put("stage", job.stage());
            }
            case DONE -> {
                out.put("status", "succeeded");
                out.put("outcome", job.outcome().body());
                out.put("http_status", job.outcome().httpStatus());
            }
            case FAILED -> {
                Map<String, Object> failure = job.outcome().body();
                out.put("status", "failed");
                out.put("error", failure.get("error"));
                out.put("reason", failure.get("reason"));
                out.put("http_status", job.outcome().httpStatus());
            }
        }
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(out));
    }

    // ══════════════════════════════════════════════════════════════════════════
    // OWNERS — extra endpoints (nexus-qnp5s)
    // ══════════════════════════════════════════════════════════════════════════

    // ══════════════════════════════════════════════════════════════════════════
    // COVERAGE ANALYTICS (nexus-3cwnx)
    // ══════════════════════════════════════════════════════════════════════════

    /**
     * GET /v1/catalog/coverage?owner_prefix=<opt>
     *
     * <p>Returns per-content-type link coverage.  Optional {@code owner_prefix}
     * parameter scopes to documents whose tumbler LIKE 'prefix.%' OR = 'prefix'.
     *
     * <p>Response: {@code {"coverage": [{"content_type":"paper","total":10,"linked":7}, ...]}}
     */
    private void handleCoverage(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        String ownerPrefix = queryParam(exchange, "owner_prefix");
        if (ownerPrefix == null) ownerPrefix = "";
        var rows = repo.coverageByContentType(tenant, ownerPrefix);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(Map.of("coverage", rows)));
    }

    // ══════════════════════════════════════════════════════════════════════════
    // ANALYTICS QUERIES (nexus-xnz0o CLI port helpers)
    // ══════════════════════════════════════════════════════════════════════════

    /** GET /v1/catalog/docs/distinct-collections — distinct non-empty physical_collection values. */
    private void handleDocsDistinctCollections(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        var colls = repo.distinctDocCollections(tenant);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(Map.of("collections", colls)));
    }

    /** GET /v1/catalog/docs/collection-counts — {physical_collection: doc_count} for all non-empty collections. */
    private void handleDocsCollectionCounts(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        var counts = repo.collectionDocCounts(tenant);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(Map.of("counts", counts)));
    }

    /**
     * GET /v1/catalog/docs/collection-counts-all — {physical_collection: doc_count}
     * for all non-empty collections, INCLUDING soft-tombstoned documents (still
     * restorable until {@code purge_trash}) — see {@link
     * CatalogRepository#collectionDocCountsIncludingDeleted}.
     *
     * <p>nexus-8tnz2 fix-round-2 EXTENSION: this is a brand-new route path,
     * not a query param on {@link #handleDocsCollectionCounts}, precisely
     * because a query param bolted onto an EXISTING route is
     * indistinguishable from "old engine ignored it" — an old engine would
     * return HTTP 200 with silently live-only data, and the client has no
     * way to detect it was talking to a pre-upgrade engine. A new path
     * cleanly 404s on an old engine instead, matching the established
     * convention already used by {@link #handleManifestNullCollection} /
     * {@link CatalogRepository#manifestNullCollectionReport} for exactly
     * this problem. Callers (t3_orphans.py's orphan-vs-tombstoned
     * classifier) MUST treat a 404 here as "engine below the required
     * floor" and refuse to classify, never fall back to live-only counts.
     */
    private void handleDocsCollectionCountsAll(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        var counts = repo.collectionDocCountsIncludingDeleted(tenant);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(Map.of("counts", counts)));
    }

    /** GET /v1/catalog/docs/orphaned — documents with no incoming or outgoing links. */
    private void handleDocsOrphaned(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        var docs = repo.orphanedDocs(tenant);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(Map.of("documents", docs)));
    }

    /**
     * GET /v1/catalog/links/orphaned — links with an endpoint that resolves to no
     * live document (nexus-ysrwi, GH #1419 issue 7).
     *
     * <p>Mirrors {@link #handleDocsOrphaned} in shape. Each row carries {@code side}
     * ("from" / "to" / "both") so the caller can distinguish a deleted target from
     * a deleted source without a follow-up query.
     */
    private void handleLinksOrphaned(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        var links = repo.orphanedLinks(tenant);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(
            Map.of("links", links, "count", links.size())));
    }

    /** GET /v1/catalog/docs/absolute-paths — documents whose file_path starts with '/'. */
    private void handleDocsAbsolutePaths(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        var docs = repo.docsWithAbsolutePaths(tenant);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(Map.of("documents", docs)));
    }

    /** GET /v1/catalog/owners/all-with-roots — owners with non-empty repo_root. */
    private void handleOwnersWithRoots(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        var owners = repo.ownersWithRoots(tenant);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(Map.of("owners", owners)));
    }

    /**
     * GET /v1/catalog/collections/owner-root?name=X — (owner_id, repo_root) for a collection.
     *
     * <p>Returns 404 when the collection does not exist.
     * Response: {"owner_id": "1.1", "repo_root": "/path/to/repo"}
     */
    private void handleCollectionOwnerRoot(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        String name = queryParam(exchange, "name");
        if (name == null || name.isBlank()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"name query param required\"}"); return;
        }
        var result = repo.collectionOwnerRoot(tenant, name);
        if (result == null) { HttpUtil.send(exchange, 404, "{\"error\":\"not found\"}"); return; }
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(result));
    }

    // ══════════════════════════════════════════════════════════════════════════
    // SCORING HOT-PATH BATCH ENDPOINTS (nexus-qnp5s)
    // ══════════════════════════════════════════════════════════════════════════

    /**
     * POST /v1/catalog/docs/chunk-counts — batch chunk_count for a set of doc_ids.
     *
     * <p>Request: {"doc_ids": ["1.1.1", "1.1.2", ...]}
     * Response: {"1.1.1": 42, "1.1.2": 17}  (missing docs absent)
     *
     * <p>Capped at {@value #MAX_BATCH_DOC_IDS} (found during
     * CatalogHandlerEnvelopeConformanceGateTest authorship: this batch
     * endpoint's doc_ids flowed straight into a jOOQ {@code .in(...)} with no
     * size guard, unlike every sibling batch endpoint — same bind-limit
     * rationale as handleManifestGetMany/handleResolveMany).
     */
    @SuppressWarnings("unchecked")
    private void handleDocChunkCounts(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        Object rawIds = body.get("doc_ids");
        List<String> docIds = rawIds instanceof List<?> l
            ? l.stream().filter(o -> o instanceof String).map(o -> (String) o).toList()
            : List.of();
        if (docIds.size() > MAX_BATCH_DOC_IDS) {
            HttpUtil.send(exchange, 400, "{\"error\":\"too many doc_ids (max "
                + MAX_BATCH_DOC_IDS + ")\"}"); return;
        }
        var counts = repo.chunkCountsForDocs(tenant, docIds);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(counts));
    }

    /**
     * POST /v1/catalog/links/from-batch — batch outbound links for a set of tumblers.
     *
     * <p>Request: {"tumblers": ["1.1.1", "1.1.2", ...]}
     * Response: {"1.1.1": [{"from_tumbler": "1.1.1", "link_type": "cites"}], ...}
     *
     * <p>Capped at {@value #MAX_BATCH_DOC_IDS} (found during
     * CatalogHandlerEnvelopeConformanceGateTest authorship: same missing-guard
     * shape as handleDocChunkCounts above).
     */
    @SuppressWarnings("unchecked")
    private void handleLinksFromBatch(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        Object rawT = body.get("tumblers");
        List<String> tumblers = rawT instanceof List<?> l
            ? l.stream().filter(o -> o instanceof String).map(o -> (String) o).toList()
            : List.of();
        if (tumblers.size() > MAX_BATCH_DOC_IDS) {
            HttpUtil.send(exchange, 400, "{\"error\":\"too many tumblers (max "
                + MAX_BATCH_DOC_IDS + ")\"}"); return;
        }
        var links = repo.linksFromBatch(tenant, tumblers);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(links));
    }

    /** POST /v1/catalog/links/upsert_many (RDR-193 Part A4, nexus-u5m5g.4): the body is {@link CatalogLinksHandler#upsertMany}. */
    private void handleLinksUpsertMany(HttpExchange exchange, String tenant, String method) throws IOException {
        linkRoutes.upsertMany(exchange, tenant, method);
    }

    /** POST /v1/catalog/links/same_content (RDR-193 Part A4, nexus-u5m5g.4): the body is {@link CatalogLinksHandler#sameContent}. */
    private void handleLinksSameContent(HttpExchange exchange, String tenant, String method) throws IOException {
        linkRoutes.sameContent(exchange, tenant, method);
    }

    /**
     * GET /v1/catalog/manifest/null_collection — read-only census of the
     * manifest population the (now-retired, RDR-191 Phase 6, nexus-o8dil.33)
     * {@code manifest_orphans}/{@code manifest_verify_all} functions
     * structurally could never see: rows with {@code collection IS NULL}
     * (T2 nexus/chroma-residue-plan-2026-08-10 §C2). EXPLICITLY NOT RETIRED
     * alongside them — the manifest-chunk FK does not cover NULL-collection
     * rows (MATCH SIMPLE exempts them), so this census remains the ONLY
     * visibility into that permanently-unenforced population.
     *
     * <p>Response: {@code {"total": <n>, "backfillable": <m>}}. {@code
     * total} is every live-document manifest row with a NULL collection;
     * {@code backfillable} named the subset the now-retired {@code
     * nexus.manifest_backfill()} would have stamped (the owning document HAS
     * a physical_collection) — historical framing, since that stamping
     * function no longer exists; the field itself is unchanged. {@code
     * total - backfillable} is PERMANENTLY excluded (ghost/sourceless
     * documents) — see {@link CatalogRepository#manifestNullCollectionReport}'s
     * javadoc. NEVER mutates.
     */
    private void handleManifestNullCollection(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        var report = repo.manifestNullCollectionReport(tenant);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(
            Map.of("total", report.get("total"),
                   "backfillable", report.get("backfillable"))));
    }

    /** True when {@code t} or a cause (depth-bounded) is a {@link java.sql.SQLException} with SQLSTATE {@code state}. */
    static boolean hasSqlState(Throwable t, String state) {
        int depth = 0;
        for (Throwable c = t; c != null && depth < 32; c = c.getCause(), depth++) {
            if (c instanceof java.sql.SQLException sql && state.equals(sql.getSQLState())) return true;
        }
        return false;
    }

    /**
     * GET /v1/catalog/manifest/section_label_fillable?limit=N (nexus-l4hds): {@code {fillable, limit, capped}}.
     *
     * <p>{@code fillable} is how many legacy manifest rows (NULL labels, {@code labels_written} false) the
     * manifest-section-labels rung could still fill from their chunk row, counted up to {@code limit} (default 1000,
     * 1 to {@link CatalogRepository#FILLABLE_COUNT_MAX_LIMIT}; anything else is a 400); {@code capped} is true when
     * the count stopped at {@code limit}, so {@code fillable} then means "at least". One tenant-scoped read-only
     * query ({@link CatalogRepository#manifestSectionLabelFillable} has the predicate), bounded by a statement
     * timeout: a count that outlasts it answers 503 {@code {"error":..., "reason":"statement_timeout"}}. A client
     * that gets a 404 is on an engine before this route, and one that gets a 503 is on an engine that could not
     * count in time; both must treat the answer as "cannot say", never as "none".
     */
    private void handleManifestSectionLabelFillable(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        int limit = 1000;
        String raw = queryParam(exchange, "limit");
        if (raw != null && !raw.isBlank()) {
            try {
                limit = Integer.parseInt(raw.trim());
            } catch (NumberFormatException e) {
                HttpUtil.send(exchange, 400, "{\"error\":\"limit must be an integer (1.." + CatalogRepository.FILLABLE_COUNT_MAX_LIMIT + ")\"}"); return;
            }
            if (limit < 1 || limit > CatalogRepository.FILLABLE_COUNT_MAX_LIMIT) {
                HttpUtil.send(exchange, 400, "{\"error\":\"limit must be 1.." + CatalogRepository.FILLABLE_COUNT_MAX_LIMIT + "\"}"); return;
            }
        }
        int fillable;
        try {
            fillable = repo.manifestSectionLabelFillable(tenant, limit);
        } catch (RuntimeException e) {
            if (!hasSqlState(e, CatalogRepository.QUERY_CANCELED)) throw e;
            // The count outlasted its statement bound. The client reads any 503 here as "cannot say" and does not
            // retry this route (a retry would run the same query again).
            log.warn("event=catalog_section_label_fillable_timeout tenant={} limit={}", tenant, limit);
            HttpUtil.send(exchange, 503,
                "{\"error\":\"section_label_fillable count exceeded its time bound\",\"reason\":\"statement_timeout\"}");
            return;
        }
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(
            Map.of("fillable", fillable, "limit", limit, "capped", fillable >= limit)));
    }

    /** GET /v1/catalog/manifest/fillable?kind=..&limit=N (nexus-f3yqd): the body is {@link CatalogBoundedReadRoutes#fillable}. */
    private void handleManifestFillable(HttpExchange exchange, String tenant, String method) throws IOException { boundedReads.fillable(exchange, tenant, method); }

    /** POST /v1/catalog/manifest/fill (nexus-f3yqd, R2): starts the fill job; see {@link CatalogManifestFillRoutes}. The poll, GET /manifest/fill/{job_id}, is the default branch above. */
    private void handleManifestFill(HttpExchange exchange, String tenant, String method) throws IOException { manifestFill.start(exchange, tenant, method); }

    /** GET /v1/catalog/manifest/foreign_collection?limit=N (GH #1611): the body is {@link CatalogBoundedReadRoutes#foreignCollection}. */
    private void handleManifestForeignCollection(HttpExchange exchange, String tenant, String method) throws IOException { boundedReads.foreignCollection(exchange, tenant, method); }

    /** GET /v1/catalog/uri_segment_census?limit=N (RDR-229 P1.2): the body is {@link CatalogBoundedReadRoutes#uriSegmentCensus}. */
    private void handleUriSegmentCensus(HttpExchange exchange, String tenant, String method) throws IOException { boundedReads.uriSegmentCensus(exchange, tenant, method); }

    /** GET /v1/catalog/sensitive?limit=N (nexus-f3yqd): the body is {@link CatalogBoundedReadRoutes#sensitive}. */
    private void handleSensitiveList(HttpExchange exchange, String tenant, String method) throws IOException { boundedReads.sensitive(exchange, tenant, method); }

    /** GET /v1/catalog/sensitive/locators?limit=N (nexus-uwggq.2.5): the body is {@link CatalogBoundedReadRoutes#sensitiveLocators}. */
    private void handleSensitiveLocators(HttpExchange exchange, String tenant, String method) throws IOException { boundedReads.sensitiveLocators(exchange, tenant, method); }
    private void handleDocsByScheme(HttpExchange exchange, String tenant, String method) throws IOException { boundedReads.byScheme(exchange, tenant, method); }
    private void handleDocsByAuthor(HttpExchange exchange, String tenant, String method) throws IOException { boundedReads.byAuthor(exchange, tenant, method); }
    private void handleDocsByMeta(HttpExchange exchange, String tenant, String method) throws IOException { boundedReads.byMeta(exchange, tenant, method); }

    /** GET /v1/catalog/stub-metadata?limit=N (nexus-f3yqd): the body is {@link CatalogStubMetadataRoute#stubMetadata}. */
    private void handleStubMetadata(HttpExchange exchange, String tenant, String method) throws IOException { stubMetadataRoute.stubMetadata(exchange, tenant, method); }

    /**
     * GET /v1/catalog/chash/conformance?dim=384 — per-table chash width-
     * conformance report (RDR-180, bead nexus-du2dw): the engine-route
     * counterpart to the local-only nexus_diag psql probe, for managed/cloud
     * installs with no direct substrate access.
     *
     * <p>Response: {@code {"dim": <d>, "tables": [{"table_name", "total",
     * "non_conformant", "sample_chashes"}, ...]}}. Tenant-scoped (SECURITY
     * INVOKER + FORCE RLS on the underlying tables) — see {@link
     * CatalogRepository#chashConformanceReport} for why that is the correct
     * scoping model here. An unsupported dim is a 400.
     */
    private void handleChashConformance(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        String dimRaw = queryParam(exchange, "dim");
        if (dimRaw == null || dimRaw.isBlank()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"dim query param required (384|768|1024)\"}"); return;
        }
        int dim;
        try {
            dim = Integer.parseInt(dimRaw);
        } catch (NumberFormatException e) {
            HttpUtil.send(exchange, 400, "{\"error\":\"dim must be an integer (384|768|1024)\"}"); return;
        }
        // requireSupportedDim inside the repo throws IllegalArgumentException for an
        // unsupported dim — caught by the outer dispatch-level handler (→ 400).
        List<Map<String, Object>> tables = repo.chashConformanceReport(tenant, dim);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(
            Map.of("dim", dim, "tables", tables)));
    }

    // ══════════════════════════════════════════════════════════════════════════
    // INDEX RUN FENCE (RUNFENCE, nexus-5xn3k.2) — memo §3.3
    //
    // RDR-191 Phase 6 (nexus-o8dil.33): the read-only diagnostic handlers
    // handleManifestVerify (GET /manifest/verify) and handleManifestVerifyAll
    // (GET /manifest/verify_all) were retired here — the manifest-chunk FK
    // (catalog-029) makes the dangling state they detected unreachable.
    // completeIndexRun below still calls through manifestVerifyCtx to the
    // SAME underlying nexus.manifest_verify(text) SQL function for its own,
    // different, write-path completeness question — that function and call
    // path are NOT removed.
    // ══════════════════════════════════════════════════════════════════════════

    /**
     * POST /v1/catalog/index-run/begin  {doc_id, content_hash, run_id, collection}
     * Idempotent. Stamps index_state='indexing' before any chunk work.
     */
    private void handleIndexRunBegin(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        String docId = (String) body.get("doc_id");
        if (docId == null || docId.isBlank()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"'doc_id' required\"}"); return;
        }
        String contentHash = (String) body.get("content_hash");
        String runId       = (String) body.get("run_id");
        String collection  = (String) body.get("collection");
        // RDR-223 (nexus-z0o2p.10): opt-in pre-run manifest snapshot, additive response fields.
        boolean snapshot = Boolean.TRUE.equals(body.get("snapshot_manifest"));
        var prior = repo.beginIndexRun(tenant, docId, contentHash, runId, collection, snapshot);
        if (prior == null) {
            HttpUtil.send(exchange, 200, "{\"ok\":true}");
            return;
        }
        Map<String, Object> response = new LinkedHashMap<>();
        response.put("ok", true);
        response.putAll(prior);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(response));
    }

    /**
     * POST /v1/catalog/index-run/begin-many  {docs: [{doc_id, content_hash, run_id}], collection}
     * Batch idempotent index_state='indexing' stamp (nexus-vw594 F1) — one HTTP
     * round trip covering an entire ChunkBatcher flush instead of one round
     * trip per file. See {@link CatalogRepository#beginIndexRunMany}.
     */
    @SuppressWarnings("unchecked")
    private void handleIndexRunBeginMany(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        Object raw = body.get("docs");
        List<Map<String, Object>> docs = raw instanceof List<?> l
            ? l.stream().filter(o -> o instanceof Map<?, ?>).map(o -> (Map<String, Object>) o).toList()
            : List.of();
        if (docs.size() > MAX_BATCH_DOC_IDS) {
            HttpUtil.send(exchange, 400, "{\"error\":\"too many docs (max "
                + MAX_BATCH_DOC_IDS + ")\"}"); return;
        }
        String collection = (String) body.get("collection");
        // RDR-223 fix round (nexus-z0o2p.19): optional, like /index-run/begin's snapshot_manifest.
        boolean snapshotManifest = Boolean.TRUE.equals(body.get("snapshot_manifest"));
        var result = repo.beginIndexRunMany(tenant, docs, collection, snapshotManifest);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(result));
    }

    /**
     * POST /v1/catalog/index-run/complete  {doc_id, content_hash, chunk_count}
     * FAIL-CLOSED verify-then-stamp — see {@link CatalogRepository#completeIndexRun}.
     * A refusal is caught in {@link #handle} ({@code IndexRunVerifyRefused}) and
     * mapped to 409 with the counts.
     */
    private void handleIndexRunComplete(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        String docId = (String) body.get("doc_id");
        if (docId == null || docId.isBlank()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"'doc_id' required\"}"); return;
        }
        String contentHash = (String) body.get("content_hash");
        if (!(body.get("chunk_count") instanceof Number)) {
            HttpUtil.send(exchange, 400, "{\"error\":\"'chunk_count' (integer) required\"}"); return;
        }
        int chunkCount = ((Number) body.get("chunk_count")).intValue();
        var result = repo.completeIndexRun(tenant, docId, contentHash, chunkCount);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(result));
    }

    /** POST /v1/catalog/index-run/fail  {doc_id, error} */
    private void handleIndexRunFail(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        String docId = (String) body.get("doc_id");
        if (docId == null || docId.isBlank()) {
            HttpUtil.send(exchange, 400, "{\"error\":\"'doc_id' required\"}"); return;
        }
        String error = (String) body.get("error");
        repo.failIndexRun(tenant, docId, error);
        HttpUtil.send(exchange, 200, "{\"ok\":true}");
    }

    // ══════════════════════════════════════════════════════════════════════════
    // MIGRATION COUNT VERIFICATION (RDR-159 P-1a)
    // ══════════════════════════════════════════════════════════════════════════

    /**
     * POST /v1/catalog/verify/relation-counts — tenant-scoped row counts for
     * the migration-verify relations.
     *
     * <p>Request:  {@code {"relations": ["nexus.memory", "nexus.plans", ...]}}
     * Response:    {@code {"counts": {"nexus.memory": 123, ...}}}
     *
     * <p>The repository whitelists relation names (the fixed migration-verify
     * set); unrecognised relations are omitted. Backs the RDR-159
     * {@code nexus.migration} count verification without a direct PG
     * connection from Python (RDR-152).
     */
    private void handleRelationCounts(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        Object raw = body.get("relations");
        List<String> relations = raw instanceof List<?> l
            ? l.stream().filter(o -> o instanceof String).map(o -> (String) o).toList()
            : List.of();
        var counts = repo.relationCounts(tenant, relations);
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(Map.of("counts", counts)));
    }

    // ══════════════════════════════════════════════════════════════════════════
    // HELPERS
    // ══════════════════════════════════════════════════════════════════════════

    private Map<String, Object> readBody(HttpExchange exchange) throws IOException {
        try (InputStream in = exchange.getRequestBody()) {
            byte[] bytes = in.readAllBytes();
            if (bytes.length == 0) return Map.of();
            Map<String, Object> body = MAPPER.readValue(bytes, MAP_TYPE);
            coverage.noteBody(exchange, body);
            return body;
        }
    }

    /**
     * POST /v1/catalog/gc_audit/record — append ONE destructive-T3-op audit row
     * (nexus-jqvzk).
     *
     * <p>Body: {@code {operation, collection?, actor?, dry_run?, chashes?[],
     * details?{}}}. Response: {@code {"id": <bigint>}}. A missing/blank
     * {@code operation} is a 400 (the outer IllegalArgumentException ladder).
     */
    private void handleGcAuditRecord(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        Map<String, Object> body = readBody(exchange);
        long id = repo.recordGcAudit(tenant, body);
        HttpUtil.send(exchange, 200, "{\"id\":" + id + "}");
    }

    /**
     * GET /v1/catalog/gc_audit/list?collection=&amp;operation=&amp;limit=&amp;offset=
     * — the audit trail, newest first (nexus-jqvzk).
     *
     * <p>Response: {@code {"entries": [{id, operation, collection, actor,
     * dry_run, chash_count, chashes, details, created_at}, ...]}}.
     */
    private void handleGcAuditList(HttpExchange exchange, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) { HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}"); return; }
        var entries = repo.listGcAudit(tenant,
            queryParam(exchange, "collection"),
            queryParam(exchange, "operation"),
            intParam(exchange, "limit", 100),
            intParam(exchange, "offset", 0));
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(Map.of("entries", entries)));
    }

    private String queryParam(HttpExchange exchange, String key) {
        String query = exchange.getRequestURI().getRawQuery();
        if (query == null) return null;
        for (String part : query.split("&")) {
            String[] kv = part.split("=", 2);
            if (kv.length == 2 && kv[0].equals(key)) {
                return java.net.URLDecoder.decode(kv[1], java.nio.charset.StandardCharsets.UTF_8);
            }
        }
        return null;
    }

    private int intParam(HttpExchange exchange, String key, int def) {
        String v = queryParam(exchange, key);
        if (v == null || v.isBlank()) return def;
        try { return Integer.parseInt(v); } catch (NumberFormatException e) { return def; }
    }

    /**
     * Boolean query param. Absent/blank yields *def*, which every caller sets
     * to the PRE-EXISTING behaviour so an older client that sends no param is
     * unaffected (nexus-ekaxn: {@code follow_alias}).
     */
    private boolean boolParam(HttpExchange exchange, String key, boolean def) {
        String v = queryParam(exchange, key);
        if (v == null || v.isBlank()) return def;
        return "1".equals(v) || "true".equalsIgnoreCase(v) || "yes".equalsIgnoreCase(v);
    }

    /**
     * Strict variant of {@link #castRows} for the manifest WRITE paths
     * (nexus-z4skl review M-1): {@code castRows} silently FILTERS non-Map
     * elements, but {@code writeManifestMany} re-extracts the ORIGINAL list
     * repo-side — so a junk element (null, bare string) validated-away here
     * would reappear mid-transaction and die reason-less into
     * failed_doc_ids, the exact failure mode this bead kills. Rejecting the
     * shape up front also keeps 400 row indices aligned with the caller's
     * actual JSON array (review L-1).
     */
    @SuppressWarnings("unchecked")
    private static List<Map<String, Object>> strictRows(Object raw) {
        if (raw == null) {
            return List.of();
        }
        if (!(raw instanceof List<?> l)) {
            throw new IllegalArgumentException("'rows' must be a list");
        }
        for (int i = 0; i < l.size(); i++) {
            if (!(l.get(i) instanceof Map)) {
                throw new IllegalArgumentException(
                    "rows[" + i + "]: every row must be an object, got "
                    + (l.get(i) == null ? "null" : l.get(i).getClass().getSimpleName()));
            }
        }
        return l.stream().map(o -> (Map<String, Object>) o).toList();
    }

    /**
     * Parse-don't-validate every row's {@code chash} at the HTTP boundary
     * (nexus-z4skl lineage, polarity inverted by RDR-180): the canonical
     * form is the FULL 64-hex sha256 digest; a bare 32-hex value is a
     * legacy (pre-flip) reference with no resolution route left
     * (nexus-lgdel.l1: chash_alias is retired) — never a write. Historically
     * a malformed chash sailed through the handlers and
     * only tripped the DB CHECK deep inside a per-row transaction, where
     * batch writers swallowed it reason-less into failed_doc_ids (3
     * deploy-gate iterations on the v0.1.24 probe). Now it
     * is a uniform 400 carrying the offending length, BEFORE any transaction.
     * The parsed value is written back canonically; repositories downstream
     * see only validated chashes.
     *
     * @throws IllegalArgumentException mapped to 400 by the dispatch catch.
     */
    private static void requireCanonicalChashes(List<Map<String, Object>> rows) {
        for (int i = 0; i < rows.size(); i++) {
            Object v = rows.get(i).get("chash");
            if (!(v instanceof String s)) {
                throw new IllegalArgumentException(
                    "rows[" + i + "]: 'chash' required (string)");
            }
            rows.get(i).put("chash",
                dev.nexus.service.db.Chash.requireCanonical(s, "rows[" + i + "]"));
        }
    }

    /**
     * nexus-tj0wu: the per-row {@code expected} guard of {@code manifest/append_many}, parsed at the boundary:
     * absent or null is no guard; otherwise an object with a canonical 64-hex {@code chash} (written back
     * lower-case) and, optionally, the labels the caller read: {@code section_title}/{@code section_type}
     * (string or null), {@code page_number} (integer or null) and {@code labels_written} (boolean), and the span
     * columns {@code line_start}, {@code line_end}, {@code char_start}, {@code char_end} (integer or null). A key
     * that is absent is not compared. Anything else is a 400, before any transaction: a guard that parsed as "no guard"
     * would write the row unguarded.
     */
    @SuppressWarnings("unchecked")
    private static void requireWellFormedExpected(List<Map<String, Object>> rows) {
        for (int i = 0; i < rows.size(); i++) {
            Object raw = rows.get(i).get("expected");
            if (raw == null) continue;
            String at = "rows[" + i + "].expected";
            if (!(raw instanceof Map<?, ?> m)) {
                throw new IllegalArgumentException(at + " must be an object");
            }
            Map<String, Object> expected = (Map<String, Object>) m;
            if (!(expected.get("chash") instanceof String chash)) {
                throw new IllegalArgumentException(at + ".chash required (string)");
            }
            expected.put("chash", dev.nexus.service.db.Chash.requireCanonical(chash, at));
            for (String k : List.of("section_title", "section_type")) {
                if (expected.containsKey(k) && expected.get(k) != null && !(expected.get(k) instanceof String)) {
                    throw new IllegalArgumentException(at + "." + k + " must be a string or null");
                }
            }
            for (String k : List.of("page_number", "line_start", "line_end", "char_start", "char_end")) {
                Object n = expected.get(k);
                if (expected.containsKey(k) && n != null
                        && !(n instanceof Integer || n instanceof Long || n instanceof Short)) {
                    throw new IllegalArgumentException(at + "." + k + " must be an integer or null");
                }
            }
            if (expected.containsKey("labels_written") && !(expected.get("labels_written") instanceof Boolean)) {
                throw new IllegalArgumentException(at + ".labels_written must be a boolean");
            }
            for (String k : expected.keySet()) {
                if (!List.of("chash", "section_title", "section_type", "page_number", "labels_written",
                        "line_start", "line_end", "char_start", "char_end").contains(k)) {
                    throw new IllegalArgumentException(at + "." + k + " is not an expected-value field");
                }
            }
        }
    }

    @SuppressWarnings("unchecked")
    private static List<Map<String, Object>> castRows(Object raw) {
        if (raw instanceof List<?> l) {
            List<Map<String, Object>> result = new ArrayList<>();
            for (Object item : l) {
                if (item instanceof Map<?, ?> m) result.add((Map<String, Object>) m);
            }
            return result;
        }
        return List.of();
    }
}
