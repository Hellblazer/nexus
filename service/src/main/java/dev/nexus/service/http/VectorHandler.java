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
import dev.nexus.service.vectors.EmbedResult;
import dev.nexus.service.vectors.EmbedderRouter;
import dev.nexus.service.vectors.EmbeddingModelUnavailableException;
import dev.nexus.service.vectors.ChunkKeyAllowlistCheck;
import dev.nexus.service.vectors.OwnerlessChunkWriteException;
import dev.nexus.service.vectors.OwnerlessWritePolicy;
import dev.nexus.service.vectors.OwnershipGuard;
import dev.nexus.service.vectors.PciQueryRing;
import dev.nexus.service.vectors.PgVectorRepository;
import dev.nexus.service.vectors.QueryVector;
import dev.nexus.service.vectors.StoreGetProjection;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.io.IOException;
import java.io.InputStream;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

/**
 * Vector HTTP endpoints — pgvector serving surface (RDR-155 P4a.2, bead nexus-1k8s1).
 *
 * <p>Routes (all under {@code /v1/vectors/}):
 * <pre>
 *   POST /v1/vectors/upsert-chunks   server-side embed + pgvector write
 *   POST /v1/vectors/upsert-reference-only  410 Gone (retired, RDR-223 Phase 3 Step 2, nexus-z0o2p.24)
 *   POST /v1/vectors/store-put               410 Gone (retired, nexus-nt76j)
 *   POST /v1/vectors/search          embed query server-side + cosine rank (multi-collection)
 *   POST /v1/vectors/query           alias for search (mirrors MCP query tool)
 *   POST /v1/vectors/hybrid-search   pgvector hybrid fusion (tsvector+pg_trgm gate, vector rank) — RDR-155 P3
 *   POST /v1/vectors/search-metadata-scoped  combined catalog-metadata-scoped query — RDR-156 P4
 *   POST /v1/vectors/search-topic-scoped     combined topic-scoped query (chunk-level) — RDR-156 P4
 *   POST /v1/vectors/search-graph-hop        combined graph-hop query (catalog BFS + rank) — RDR-156 P4
 *   POST /v1/vectors/search-aspect-scoped    combined aspect-filtered query (vector rank + document_aspects predicate) — RDR-156 D5
 *   POST /v1/vectors/get             get chunks by metadata where-filter (incremental-sync staleness check);
 *                                    include_non_live=true returns ids+metadata physically stored, ignoring
 *                                    live(c) (RDR-192 Step 5 amendment, nexus-wbfpw.10)
 *   POST /v1/vectors/get-all-metadata  ids+metadata for an ENTIRE collection in one round trip (nexus-duoak);
 *                                    include_non_live=true per the same RDR-192 amendment as /get above
 *   POST /v1/vectors/store-get       fetch chunks by IDs (MCP store_get/store_get_many);
 *                                    include_non_live=true returns ids+metadatas of the rows physically stored
 *   POST /v1/vectors/get-embeddings  fetch stored vectors by IDs (migration/audit)
 *   POST /v1/vectors/store-list      list collection (MCP store_list)
 *   POST /v1/vectors/store-delete    delete by IDs (MCP store_delete)
 *   POST /v1/vectors/update-metadata metadata-only update (frecency reindex)
 *   GET  /v1/vectors/collections     list the tenant's collections
 *   GET  /v1/vectors/count           count chunks in a collection
 *   GET  /v1/vectors/stats           per-collection live stats (count/dim/last_write) — RDR-156 P3
 *   POST /v1/vectors/embed           embed-only (parity gate); 503 without a router
 *   POST /v1/vectors/manifest-less-census  read-only manifest-less classification — RDR-192 S2
 *   POST /v1/vectors/reapable        read-only listing of the chunks reapable(c) selects — RDR-192 S8
 * </pre>
 *
 * <p><strong>Fused rerank stage (RDR-188, bead nexus-9o6y2.2).</strong> The five
 * search routes (search/query, hybrid-search, search-metadata-scoped,
 * search-topic-scoped, search-graph-hop) accept optional {@code "rerank": true}
 * + {@code "rerank_top_k": N} (cap on rows returned) and {@code "rerank_max_candidates": N}
 * (cap on rows SCORED: the first N in input order, the rest returned unscored behind
 * them) request fields. With {@code rerank=true} the
 * response becomes the {@link RerankStage} object envelope
 * ({@code {"results": [...], "rerank_degraded": ...}}) — rows are reranked
 * server-side on content already fetched under RLS, and any scoring failure
 * degrades LOUD via {@code rerank_degraded=true} + {@code rerank_error}, never
 * a silent fallback to distance order. Without the field the bare-array
 * envelope is byte-shape unchanged.
 *
 * <p><strong>Tenant contract (skp06 supersession).</strong> Every serving op is
 * scoped by the SERVER-RESOLVED tenant from {@link RequestContext} under FORCE RLS —
 * a bearer bound to another tenant sees and affects exactly 0 rows. The Chroma-era
 * collection-name boundary (and the never-built skp06 app-layer guard) is replaced
 * by native RLS.
 *
 * <p><strong>Envelope parity.</strong> Response envelopes are byte-shape-identical
 * to the retired Chroma path (locked by {@code PgVectorServingContractTest}), so the
 * Python {@code _ServiceCollectionStub} / {@code HttpVectorClient} port unchanged.
 *
 * <p><strong>/get {@code include} parameter (P4a.2 decision, recorded on
 * nexus-1k8s1):</strong> the {@code include} field the Python stub sends is accepted
 * and IGNORED — /get always returns the full {@code {ids, documents, metadatas}}
 * envelope. Honouring {@code include} would make the envelope shape request-dependent
 * for no consumer benefit (the stub normalises all three keys unconditionally).
 *
 * <p><strong>Error mapping (P4a.2 decision, recorded on nexus-1k8s1):</strong>
 * {@link IllegalArgumentException} messages (including
 * {@code dimForCollection}'s, which echo the collection name) pass verbatim into
 * 400 bodies — the collection name is the caller's own request data and the bearer
 * is already tenant-bound, so nothing crosses a trust boundary. The Chroma quota
 * 413 mapping is retired with the Chroma serving path: pgvector imposes no
 * record-count / document-size quotas (RDR-155 §Retire).
 *
 * <p>503 when no {@link PgVectorRepository} is wired (matches the /embed
 * absent-router pin): a service constructed without a vector backend refuses
 * loudly instead of NPEing.
 */
public final class VectorHandler implements HttpHandler {

    private static final Logger log = LoggerFactory.getLogger(VectorHandler.class);

    static final ObjectMapper MAPPER = new ObjectMapper()
            .registerModule(new JavaTimeModule())
            .disable(SerializationFeature.WRITE_DATES_AS_TIMESTAMPS)
            .configure(DeserializationFeature.FAIL_ON_UNKNOWN_PROPERTIES, false)
            .setSerializationInclusion(JsonInclude.Include.ALWAYS);

    private static final TypeReference<Map<String, Object>> MAP_TYPE = new TypeReference<>() {};

    /**
     * Upper bound on {@code ids} accepted by {@code /v1/vectors/store-get}
     * (nexus-hdx2u E2). Same value and rationale as {@code CatalogHandler
     * .MAX_BATCH_DOC_IDS} — well under PostgreSQL's 32767-parameter
     * Bind-message hard limit.
     */
    private static final int MAX_BATCH_IDS = 1000;

    /**
     * Engine↔conexus protocol header name (bead nexus-ehc4q).
     * The conexus edge proxy reads this value and injects it into the usage counter.
     * Absent (not "0") when {@code tokens == 0} — zero means "no billable usage" (e.g.
     * ONNX local-mode), which is meaningless to the proxy and must not be ingested.
     */
    public static final String USAGE_TOKENS_HEADER = "X-Nexus-Usage-Tokens";

    /**
     * RDR-204 Phase 2 fix round 2 (nexus-ft04v.16 fix round 2, S1, coordinator
     * design change): names dropped by {@link PgVectorRepository#registeredSurvivors}
     * from a multi-collection fan-out read, each name form-encoded as UTF-8 (a space is {@code +}, other bytes {@code %XX})
     * ({@link SkippedCollectionsHeader#encode}) and the names joined with a comma. Since
     * RDR-229 P3.6 a label may hold a space, non-ASCII letters and (should the comma
     * ruling be relaxed) a comma, none of which a raw header value carries safely
     * (nexus-5clu8); a legacy name of letters, digits, {@code _}, {@code -} and
     * {@code .} encodes to itself, so an older client reads it unchanged. Set ONLY when at least one name was dropped;
     * absent otherwise. A header, never a body field, so the response body stays
     * byte-identical to before this feature existed on every route in every case
     * — the shipped 7.37.0 client unwraps a body object envelope only when
     * {@code rerank=true} was requested, so a body-level field would break every
     * other caller in exactly the window this mechanism exists to degrade
     * gracefully through.
     */
    public static final String SKIPPED_COLLECTIONS_HEADER = "X-Nexus-Skipped-Collections";

    private final EmbedderRouter      embedderRouter;
    private final PgVectorRepository  pgRepo;
    private final RerankStage         rerankStage;

    /** Test seam (GH #1716): the stage this handler's constructor built, so a wiring test can see its cap. */
    RerankStage rerankStage() {
        return rerankStage;
    }
    private final OwnerlessWritePolicy ownerlessWritePolicy;
    /** RDR-236 Step 2a (nexus-6pfgb.66): the log-mode chunk-metadata allow-list the two metadata-writing routes ask. */
    private final ChunkKeyAllowlistCheck chunkKeyCheck;
    /** RDR-222 Phase 1: null when the handler is built without a ledger; a keyed request is then refused. */
    private final KeyedSweep keyedSweep;
    /**
     * RDR-134 Step 2 (nexus-7fku2.1.2): the topic-coverage cache the routes in {@link #COVERAGE_OPS} drop through
     * {@link #coverage}. Null when the handler is built without one (nothing is cached to invalidate).
     */
    private final dev.nexus.service.db.TaxonomyCoverage taxonomyCoverage;
    private final CoverageInvalidation coverage;

    /**
     * The routes that change which chunks are live or what a count sees: a store, and the two restores that put
     * quarantined chunks back into their origin collection (re-referenced, so live and unassigned there).
     * {@code /store-delete} is not listed: it deletes only chunks no manifest row names (PgVectorRepository#delete),
     * which are in neither count. {@code /gc/quarantine-orphans} moves manifest-less chunks and {@code
     * /gc/expire-quarantine} deletes quarantine rows: neither touches a live chunk.
     */
    private static final java.util.Set<String> COVERAGE_OPS =
        java.util.Set.of("/upsert-chunks", "/gc/restore-rereferenced", "/gc/quarantine-restore");
    /**
     * nexus-4lnn1.1.3 (RDR-230): the recall canary's query ring. Bound late by {@link #queryRing}, because the ring
     * needs the router's valid-index set, which Main builds after the service; {@code null} (a handler built without
     * one, or before the bind) admits nothing.
     */
    private volatile PciQueryRing queryRing;

    /**
     * @param embedderRouter collection-aware embedder router for /embed (may be null —
     *                       /embed answers 503, the pinned absent-router behaviour)
     * @param pgRepo         pgvector repository serving every storage/query route
     *                       (may be null — all serving routes answer 503)
     */
    public VectorHandler(EmbedderRouter embedderRouter, PgVectorRepository pgRepo) {
        this(embedderRouter, pgRepo, null);
    }

    /**
     * Full wiring (RDR-188 bead nexus-9o6y2.2).
     *
     * @param embedderRouter collection-aware embedder router for /embed (may be null —
     *                       /embed answers 503, the pinned absent-router behaviour)
     * @param pgRepo         pgvector repository serving every storage/query route
     *                       (may be null — all serving routes answer 503)
     * @param reranker       reranker for the fused rerank stage on the search routes
     *                       (may be null — {@code rerank=true} requests degrade LOUD
     *                       with {@code rerank_error="no reranker configured..."})
     */
    public VectorHandler(EmbedderRouter embedderRouter, PgVectorRepository pgRepo,
                         dev.nexus.service.vectors.Reranker reranker) {
        this(embedderRouter, pgRepo, reranker, OwnerlessWritePolicy.fromEnv());
    }

    /**
     * Full wiring plus the ownerless-write policy (RDR-223 Phase 3 Step 2, nexus-z0o2p.24).
     *
     * @param ownerlessWritePolicy what {@code upsert-chunks} does with a chash that
     *                             has no live manifest row: refuse it (the default) or log and count it
     */
    public VectorHandler(EmbedderRouter embedderRouter, PgVectorRepository pgRepo,
                         dev.nexus.service.vectors.Reranker reranker,
                         OwnerlessWritePolicy ownerlessWritePolicy) {
        this(embedderRouter, pgRepo, reranker, ownerlessWritePolicy, null);
    }

    /**
     * Full wiring plus the request ledger (RDR-222 Phase 1, nexus-yye8l.5).
     *
     * @param requestLedger the ledger the three bounded sweep forms record an {@code Idempotency-Key} in
     *                      (may be null: a keyed request is then refused {@code idempotency_key_unsupported})
     */
    public VectorHandler(EmbedderRouter embedderRouter, PgVectorRepository pgRepo,
                         dev.nexus.service.vectors.Reranker reranker,
                         OwnerlessWritePolicy ownerlessWritePolicy,
                         dev.nexus.service.db.RequestLedger requestLedger) {
        this(embedderRouter, pgRepo, reranker, ownerlessWritePolicy, requestLedger, new ChunkKeyAllowlistCheck());
    }

    /**
     * Full wiring plus the chunk-metadata allow-list check (RDR-236 Phase 4 Step 2a, nexus-6pfgb.66). {@code
     * NexusService} passes the one instance it also hands the catalog handler and evicts per tenant.
     */
    public VectorHandler(EmbedderRouter embedderRouter, PgVectorRepository pgRepo,
                         dev.nexus.service.vectors.Reranker reranker,
                         OwnerlessWritePolicy ownerlessWritePolicy,
                         dev.nexus.service.db.RequestLedger requestLedger,
                         ChunkKeyAllowlistCheck chunkKeyCheck) {
        this(embedderRouter, pgRepo, reranker, ownerlessWritePolicy, requestLedger, chunkKeyCheck, null);
    }

    /**
     * Full wiring plus the topic-coverage cache (RDR-134 Step 2, nexus-7fku2.1.2). {@code NexusService} passes the one
     * instance it also hands the taxonomy and catalog handlers, so a write on any of the three invalidates the same cache.
     */
    public VectorHandler(EmbedderRouter embedderRouter, PgVectorRepository pgRepo,
                         dev.nexus.service.vectors.Reranker reranker,
                         OwnerlessWritePolicy ownerlessWritePolicy,
                         dev.nexus.service.db.RequestLedger requestLedger,
                         ChunkKeyAllowlistCheck chunkKeyCheck,
                         dev.nexus.service.db.TaxonomyCoverage taxonomyCoverage) {
        this.taxonomyCoverage = taxonomyCoverage;
        this.coverage = new CoverageInvalidation(taxonomyCoverage, COVERAGE_OPS);
        this.chunkKeyCheck = java.util.Objects.requireNonNull(chunkKeyCheck, "chunkKeyCheck");
        this.embedderRouter = embedderRouter;
        this.pgRepo         = pgRepo;
        this.rerankStage    = new RerankStage(reranker, RerankStage.maxLexicalExtrasFromEnv(System::getenv));
        this.ownerlessWritePolicy = ownerlessWritePolicy;
        this.keyedSweep     = requestLedger == null ? null : new KeyedSweep(requestLedger);
    }

    /**
     * Bind the query ring that the search routes admit to ({@code /search}, {@code /search-per-collection},
     * {@code /hybrid-search} and the four scoped routes). Idempotent.
     */
    public void queryRing(PciQueryRing ring) {
        this.queryRing = ring;
    }

    /** The coverage cache this handler invalidates on a write; null when built without one. */
    public dev.nexus.service.db.TaxonomyCoverage taxonomyCoverage() {
        return taxonomyCoverage;
    }

    /**
     * Admit a search's vector to the query ring. Called AFTER the response has been sent, so the ring costs the
     * search nothing; never throws ({@link PciQueryRing#admit} contains its own failures).
     */
    private void admitToQueryRing(String tenant, QueryVector query) {
        PciQueryRing ring = queryRing;
        if (ring != null) {
            ring.admit(tenant, query);
        }
    }

    @Override
    public void handle(HttpExchange exchange) throws IOException {
        String coverageTenant = RequestContext.tenant();
        final boolean armed = coverage.arm(exchange,
            exchange.getRequestURI().getPath().replaceFirst("^/v1/vectors", ""), coverageTenant);
        try {
            dispatch(exchange);
        } finally {
            coverage.finish(exchange, coverageTenant, armed);
            // A keyed sweep arms a before-send hook that HttpUtil.send fires; if the handler returned without
            // sending (it always sends today), drop it rather than let it sit in the registry.
            HttpUtil.discardBeforeSend(exchange);
        }
    }

    private void dispatch(HttpExchange exchange) throws IOException {
        String path = exchange.getRequestURI().getPath();
        // Strip prefix /v1/vectors → /upsert-chunks, /search, etc.
        String op = path.replaceFirst("^/v1/vectors", "");
        String method = exchange.getRequestMethod().toUpperCase(Locale.ROOT);

        try {
            switch (op) {
                case "/upsert-chunks" -> handleUpsertChunks(exchange, method);
                case "/upsert-reference-only" -> handleUpsertReferenceOnlyGone(exchange); // RDR-223 P3.2: retired
                case "/store-put"     -> handleStorePutGone(exchange);   // nexus-nt76j: retired
                case "/search"        -> handleSearch(exchange, method);
                case "/query"         -> handleSearch(exchange, method);   // alias
                case "/search-per-collection" -> handleSearchPerCollection(exchange, method);  // nexus-tu8wp.1
                case "/hybrid-search" -> handleHybridSearch(exchange, method);  // RDR-155 P3
                case "/search-metadata-scoped" -> handleSearchMetadataScoped(exchange, method);  // RDR-156 P4
                case "/search-topic-scoped"    -> handleSearchTopicScoped(exchange, method);     // RDR-156 P4
                case "/search-graph-hop"       -> handleSearchGraphHop(exchange, method);        // RDR-156 P4 (houg9)
                case "/search-aspect-scoped"   -> handleSearchAspectScoped(exchange, method);    // RDR-156 D5 (ubnwk)
                case "/get"           -> handleGet(exchange, method);
                case "/get-all-metadata" -> handleGetAllMetadata(exchange, method);
                case "/store-get"     -> handleStoreGet(exchange, method);
                case "/get-embeddings" -> handleGetEmbeddings(exchange, method);
                case "/store-list"    -> handleStoreList(exchange, method);
                case "/store-delete"  -> handleStoreDelete(exchange, method);
                case "/update-metadata" -> handleUpdateMetadata(exchange, method);
                case "/collections"   -> handleCollections(exchange, method);
                case "/count"         -> handleCount(exchange, method);
                case "/stats"         -> handleStats(exchange, method);   // RDR-156 P3
                case "/embed"         -> handleEmbed(exchange, method);    // parity gate
                case "/gc/quarantine-orphans"  -> handleGcQuarantineOrphans(exchange, method);   // RDR-191 P1
                case "/gc/restore-rereferenced" -> handleGcRestoreRereferenced(exchange, method); // RDR-191 P1
                case "/gc/expire-quarantine"   -> handleGcExpireQuarantine(exchange, method);     // RDR-191 P1
                case "/gc/quarantine-restore"  -> handleGcQuarantineRestore(exchange, method);    // RDR-192 S9 Day-2
                case "/manifest-less-census"   -> handleManifestLessCensus(exchange, method);     // RDR-192 S2
                case "/reapable"               -> handleReapable(exchange, method);               // RDR-192 S8
                default -> HttpUtil.send(exchange, 404, "{\"error\":\"not found\"}");
            }
        } catch (SkipHandlerException e) {
            // Response already sent (405 / 503 / 401 guard) — nothing further.
        } catch (dev.nexus.service.vectors.UpstreamAuthException e) {
            // nexus-pmhpc: upstream (Voyage) rejected OUR credentials — an
            // operator/config problem on every embedding-bearing route
            // (search, query, hybrid, upsert-chunks). 502 Bad Gateway with the
            // actionable detail, never an opaque 500.
            String authDetail = dev.nexus.service.vectors.UpstreamStatusException.clip(e.getMessage());
            log.error("event=vector_upstream_auth_failed op={} error={}", op, authDetail);
            HttpUtil.send(exchange, 502, json(Map.of("error", authDetail)));
        } catch (dev.nexus.service.vectors.UpstreamRateLimitedException e) {
            // nexus-99r7y: Voyage is rate limiting and the embedder's bounded
            // budget could not absorb it. An HONEST 429 + Retry-After of our
            // own, sent with ~10s of margin under the public edge's 30s
            // upstream bound — never the opaque edge-timeout 5xx the
            // 2026-08-15 incident produced. The header is what the client's
            // rate brake (conexus-cy9u7) keys on.
            log.warn("event=vector_upstream_rate_limited op={} retry_after_s={} error={}",
                     op, e.retryAfterSeconds(), e.getMessage());
            exchange.getResponseHeaders().set("Retry-After", Long.toString(e.retryAfterSeconds()));
            HttpUtil.send(exchange, 429, json(Map.of(
                "error", e.getMessage(),
                "retry_after_seconds", e.retryAfterSeconds())));
        } catch (dev.nexus.service.vectors.UpstreamStatusException e) {
            // The embedder (CceEmbedder or VoyageEmbedder) gave up on a non-2xx Voyage status, on every
            // embedding-bearing route. UpstreamStatusException#mappedHttpStatus is the one rule shared with
            // CatalogHandler: 422 when Voyage refused this request's content, 502 for any other 4xx (an
            // operator-side failure), and a 5xx answers the opaque 500 as the generic arm below does. The
            // message is clipped so an upstream body is never echoed whole.
            int mapped = e.mappedHttpStatus();
            if (mapped != 0) {
                log.warn("event=vector_upstream_rejected op={} upstream_status={} answered={} error={}",
                         op, e.status(), mapped, e.detail());
                HttpUtil.send(exchange, mapped, json(Map.of("error", e.detail(), "upstream_status", e.status())));
            } else {
                log.error("event=vector_handler_error op={}", op, e);
                HttpUtil.send(exchange, 500, json(Map.of("error", "internal server error")));
            }
        } catch (dev.nexus.service.vectors.SearchStatementTimeoutException e) {
            // search-503: the search statement hit statement_timeout (SQLSTATE 57014), or the single-statement search had no
            // time left for its exact re-run. 503 with a stable reason and the figures the client reads (bound_ms,
            // collection_count, route), never the opaque 500 it was. The client does not resend it, since the same
            // statement runs to the same bound again; Retry-After is that bound in seconds, for a gateway that does. One structured line
            // names what ran; the failed statement's cause rides on the exception.
            String timeoutReason = dev.nexus.service.vectors.SearchStatementTimeoutException.SEARCH_STATEMENT_TIMEOUT_REASON;
            log.warn("event=vector_search_statement_timeout op={} tenant={} n_results={} reason={} bound_ms={} "
                     + "collection_count={} route={} collections={}", op, e.tenant(), e.nResults(), timeoutReason,
                     e.boundMs(), e.collectionCount(), e.route(), e.collectionsLabel());
            exchange.getResponseHeaders().set("Retry-After", Long.toString(e.retryAfterSeconds()));
            HttpUtil.send(exchange, 503, json(e.body()));
        } catch (dev.nexus.service.vectors.SearchFanoutExhaustedException e) {
            // RDR-270 D1: the partitioned search ran out of arm permits or fan-out budget before every arm finished. 503, retryable (permits free
            // up as other requests finish), naming the collections not yet finished; the new reason is its own wire-contract entry.
            log.warn("event=vector_search_fanout_exhausted op={} tenant={} n_results={} cut={} budget_ms={} collection_count={} route={} collections={}",
                     op, e.tenant(), e.nResults(), e.cut().wire(), e.budgetMs(), e.collectionCount(), e.route(), e.collectionsLabel());
            exchange.getResponseHeaders().set("Retry-After", Long.toString(e.retryAfterSeconds()));
            HttpUtil.send(exchange, 503, json(e.body()));
        } catch (EmbeddingModelUnavailableException e) {
            // nexus-pebfx.2: well-formed request, unservable in this embedding
            // mode (e.g. voyage-* collection while the service has no Voyage
            // credentials) → 422, distinguishable from a malformed request (400).
            log.warn("event=vector_model_unavailable op={} error={}", op, e.getMessage());
            HttpUtil.send(exchange, 422, json(Map.of("error", e.getMessage())));
        } catch (dev.nexus.service.vectors.VoyageTooManyTokensException e) {
            // RDR-195 gate remediation (nexus-kmtlp.11 fix 2, 2026-08-19): a precisely
            // typed, actionable oversize-batch condition must not launder into the
            // generic 500 arm below — that laundering is exactly the opaque-500 symptom
            // this exception exists to replace, one layer up (substantive-critic finding
            // 2, T2 substantive-critique-rdr195-phase2-da9c61781-2026-08-19). 422, not
            // 500 (the opaque outcome being fixed) and not one of the client's
            // _GATEWAY_RETRY_CODES {502,503,504} — resending the identical oversize body
            // is guaranteed to fail again and re-bills Voyage tokenization.
            log.warn("event=vector_too_many_tokens_in_batch op={} model={} batch_size={} "
                    + "sub_requests={} error={}",
                    op, e.model(), e.batchSize(), e.subRequests(), e.getMessage());
            HttpUtil.send(exchange, 422, json(Map.of(
                    "error", e.errorCode(),
                    "detail", e.getMessage(),
                    "sub_requests", e.subRequests(),
                    "batch_size", e.batchSize(),
                    "model", e.model())));
        } catch (dev.nexus.service.vectors.RequestDeadlineExceededException e) {
            // nexus-8hdg9 phase 2: the request's embed deadline (RequestContext,
            // minted by AuthFilter from RequestDeadline.deadlineMsFromEnv() for
            // EVERY route, not just upsert -- see RequestDeadlineExceededException's
            // javadoc) had already elapsed at a check point. 503, deliberately
            // INSIDE the client's _GATEWAY_RETRY_CODES {502,503,504}: an honest
            // slow-server signal, so the client's gateway retry + backoff
            // (http_vector_client.py) is the correct response -- not a silent
            // hang, and not the opaque 500 arm below. Retry-After + retry_after_seconds
            // mirror UpstreamRateLimitedException's arm exactly (critique remediation,
            // T2 critique-nexus-8hdg9-p2-5ce59b36d [24651] finding 1): without it the
            // gateway retry's fixed 2/5/10s schedule would fire three more full-cost
            // embeds against an already-loaded server once phases 3/4 make this
            // reachable in production. No embed-loop check point raises this yet
            // (phases 3/4, nexus-8hdg9.3/.4); this arm is exercised directly by
            // VectorHandlerDeadlineMappingTest.
            log.warn("event=vector_request_deadline_exceeded op={} retry_after_s={} error={}",
                     op, e.retryAfterSeconds(), e.getMessage());
            // nexus-qajw7: the shared shape also carries whether work was refused
            // or aborted, which the client budgets its retries by.
            HttpUtil.sendRequestDeadlineExceeded(exchange, e);
        } catch (dev.nexus.service.vectors.OrtInitGate.ShutdownInProgressException e) {
            // nexus-o5xyx.3: the process is exiting and refused to start native ONNX
            // work. Ahead of the IllegalStateException arm it extends (422 there would
            // read as "unprocessable"); 503 is inside the client's gateway retry codes,
            // so the request is retried against the restarted engine.
            log.info("event=vector_refused_shutting_down op={} error={}", op, e.getMessage());
            HttpUtil.send(exchange, 503, json(Map.of("error", e.getMessage())));
        } catch (dev.nexus.service.vectors.SearchFanoutTransientException e) {
            // nexus-tu8wp.1: a per-collection search statement failed transiently (connection
            // loss, shutdown, resource exhaustion, a lock timeout; NOT a statement timeout, which
            // is isolated per collection). The WHOLE request fails, never a partial result. 503, inside the
            // client's gateway retry codes, with the same Retry-After shape the deadline arm uses.
            long retryAfter = dev.nexus.service.vectors.RequestDeadlineExceededException.DEFAULT_RETRY_AFTER_SECONDS;
            log.warn("event=vector_search_fanout_transient op={} sqlstate={} error={}",
                     op, e.sqlState(), e.getMessage());
            exchange.getResponseHeaders().set("Retry-After", Long.toString(retryAfter));
            HttpUtil.send(exchange, 503, json(Map.of(
                "error", e.getMessage(),
                "retry_after_seconds", retryAfter)));
        } catch (OwnerlessChunkWriteException e) {
            // RDR-223 Phase 3 Step 2 (nexus-z0o2p.24): the write names a chash no live document
            // owns. 422 (well-formed, refused), with a reason a client can branch on and the first
            // few offending chashes; not one of the client's gateway retry codes, since resending
            // the identical write is refused identically. The repository logged the refusal.
            HttpUtil.send(exchange, 422, json(Map.of(
                "error", e.getMessage(),
                "reason", HttpUtil.OWNERLESS_CHUNK_WRITE_REASON,
                "unowned_count", e.unownedCount(),
                "requested_count", e.requestedCount(),
                "unowned_chashes", e.unownedSample())));
        } catch (IllegalArgumentException e) {
            log.debug("event=vector_bad_request op={} error={}", op, e.getMessage());
            HttpUtil.send(exchange, 400, json(Map.of("error", e.getMessage())));
        } catch (IllegalStateException e) {
            // Shared arm for every well-formed-but-rejected request across routes:
            // get-all-metadata's row-count cap (too big for the single-round-trip
            // fast path) and the repository's own state guards land here.
            // 422 distinguishes this from a malformed request (400) or a real
            // server error (500); the Python client falls back to paginated /get
            // (or surfaces the error) on any non-2xx, so the exact code just needs
            // to be non-2xx and logged with enough op context to disambiguate.
            log.debug("event=vector_illegal_state op={} error={}", op, e.getMessage());
            HttpUtil.send(exchange, 422, json(Map.of("error", e.getMessage())));
        } catch (PgVectorRepository.QuarantineRestoreBusyException e) {
            // nexus-wbfpw.49: the restore's lock or statement bound tripped. A typed, retryable 503 with the stable
            // reason a client branches on and a Retry-After, never the opaque 500. POST /gc/quarantine-restore is a
            // non-idempotent sweep route, so the client's gateway ladder does not retry it by itself; the CLI reads
            // this body and says so. nexus-wbfpw.55: a restore across several quarantine siblings is one
            // transaction per sibling, so "nothing_moved" is true only when no earlier sibling had committed; when
            // one had, the body carries the audit rows it wrote and the chashes it restored or attached.
            log.warn("event=quarantine_restore_busy op={} nothing_moved={} audit_ids={} error={}", op,
                !e.somethingMoved(), e.auditIds(), e.getMessage());
            exchange.getResponseHeaders().set("Retry-After",
                Integer.toString(PgVectorRepository.QuarantineRestoreBusyException.RETRY_AFTER_SECONDS));
            HttpUtil.send(exchange, 503, json(Map.of(
                "error", e.getMessage(),
                "reason", HttpUtil.QUARANTINE_RESTORE_BUSY_REASON,
                "retry_after_seconds", PgVectorRepository.QuarantineRestoreBusyException.RETRY_AFTER_SECONDS,
                "nothing_moved", !e.somethingMoved(),
                "audit_ids", e.auditIds(),
                "moved_chashes", e.movedChashes())));
        } catch (KeyedRestoreBodyOverCapException e) {
            // nexus-k9kr9: the keyed restore's 200 body, as the ledger would store it, is over the stored-response
            // cap. Thrown from inside the keyed transaction (the marker builds the body), so nothing moved and the
            // ledger row reads rolled_back with this status. 422, not one of the client's retry codes: the same
            // request builds the same body. The reason and both sizes are in the body for the operator.
            log.warn("event=keyed_restore_body_over_cap op={} body_bytes={} cap_bytes={}", op, e.bodyBytes(), e.capBytes());
            HttpUtil.send(exchange, 422, json(Map.of(
                "error", KEYED_RESTORE_BODY_OVER_CAP,
                "body_bytes", e.bodyBytes(),
                "cap_bytes", e.capBytes(),
                "detail", e.getMessage())));
        } catch (dev.nexus.service.db.RequestLedger.ClaimContendedException e) {
            // nexus-yye8l.20: the request ledger could not settle the key in its bounded claim rounds, because
            // other attempts kept taking or purging the row between this one's read and write. Nothing was
            // written for this attempt, so a resend with the same key is safe: 503, inside the client's gateway
            // retry codes, not the 422 ("do not resend") the IllegalStateException arm gave it before.
            // nexus-yye8l.22: also a claim whose lock wait tripped lock_timeout and whose follow-up read found the
            // row absent or open to takeover; nothing was written either. A trip on a row another attempt holds
            // (a marker transaction stalled between its UPDATE and its COMMIT) never reaches here: the ledger
            // answers InFlight for it, which KeyedSweep sends as the 409 the client polls on.
            log.warn("event=request_ledger_claim_contended op={} error={}", op, e.getMessage());
            exchange.getResponseHeaders().set("Retry-After", Integer.toString(KeyedSweep.CLAIM_CONTENDED_RETRY_AFTER_SECONDS));
            HttpUtil.send(exchange, 503, json(Map.of(
                "error", KeyedSweep.CLAIM_CONTENDED_ERROR,
                "retry_after_seconds", KeyedSweep.CLAIM_CONTENDED_RETRY_AFTER_SECONDS)));
        } catch (Exception e) {
            // Shared typed-DB-error ladder: pool-exhaustion 503 + class-23 409
            // (nexus-h8rf6.2 / nexus-7e057) — see HttpUtil.sendTypedDbError.
            if (!HttpUtil.sendTypedDbError(exchange, e, log, "vector_handler",
                    "op=" + op)) {
                log.error("event=vector_handler_error op={}", op, e);
                HttpUtil.send(exchange, 500, json(Map.of("error", "internal server error")));
            }
        }
    }

    // ── Per-request guards ────────────────────────────────────────────────────

    /**
     * The ownership check a chunk-write route asks the repository for (RDR-223 Phase 3 Step 2,
     * nexus-z0o2p.24): every chash in the request must have a live manifest row in the collection.
     * The policy decides whether a miss refuses the request or is only logged and counted.
     */
    private OwnershipGuard ownershipGuard(HttpExchange ex, String route) {
        var headers = ex.getRequestHeaders();
        return new OwnershipGuard(ownerlessWritePolicy.mode(), route,
                headers.getFirst("User-Agent"), headers.getFirst(CLIENT_VERSION_HEADER));
    }

    /** The chunk-metadata allow-list (RDR-236 Phase 4 Step 2, nexus-6pfgb.66): true when it answered the 422 and the caller returns. */
    private boolean observeChunkKeys(HttpExchange ex, String tenant, String collection, String route,
                                     List<Map<String, Object>> metadatas, int requested) throws IOException {
        return ChunkKeyGate.refused(ex, chunkKeyCheck, tenant, collection, route, metadatas, requested);
    }

    /**
     * Header the final-cut client's vector, T2, catalog and scratch clients send (RDR-223 Phase 3
     * Step 2, nexus-z0o2p.24): the conexus version. The hook paths (mailbox drain, tuple ledger
     * projection) and the engine-status probe do not send it. The ownerless-write log line carries
     * it, and its absence names a client older than the cut or one of those paths.
     */
    public static final String CLIENT_VERSION_HEADER = "X-Nexus-Client-Version";

    /** The policy this handler applies to ownerless chunk writes; the test seam and the status source. */
    public OwnerlessWritePolicy ownerlessWritePolicy() {
        return ownerlessWritePolicy;
    }

    /**
     * 503 + skip when no pgvector repository is wired (matches the /embed
     * absent-router pattern: refuse explicitly, never NPE).
     */
    private PgVectorRepository requirePgRepo(HttpExchange ex) throws IOException {
        if (pgRepo == null) {
            HttpUtil.send(ex, 503, json(Map.of(
                    "error", "vector serving not configured (no pgvector repository)")));
            throw new SkipHandlerException();
        }
        return pgRepo;
    }

    /**
     * The SERVER-RESOLVED tenant for this request. Defense-in-depth, deliberately
     * redundant: AuthFilter rejects unauthenticated requests before this handler
     * runs, and TenantScope.withTenant fails loud on a blank tenant. This guard
     * exists because RLS is the tenant boundary on the pgvector path — if this
     * handler is ever instantiated without the filter, it must refuse, not widen.
     */
    private String requireTenant(HttpExchange ex) throws IOException {
        String tenant = RequestContext.tenant();
        if (tenant == null || tenant.isBlank()) {
            HttpUtil.send(ex, 401, json(Map.of("error", "no resolved tenant for request")));
            throw new SkipHandlerException();
        }
        return tenant;
    }

    // ── Handlers ──────────────────────────────────────────────────────────────

    /**
     * POST /v1/vectors/upsert-chunks
     *
     * <p>Primary Seam B write path.  Python sends chunk text (not vectors);
     * this service embeds + writes to the dispatched {@code chunks_<dim>} table.
     *
     * <p>Request:
     * <pre>
     * {
     *   "collection": "knowledge__owner__model__v1",
     *   "ids":        ["sha256hex...", ...],
     *   "documents":  ["chunk text", ...],
     *   "metadatas":  [{...}, ...]    // optional; length must match ids if provided
     *   "force_re_embed": false,      // optional, default false — see below
     *   "delete_keys": ["k", ...]     // optional (nexus-y8xjh) — see below
     * }
     * </pre>
     *
     * <p>{@code force_re_embed} (RDR-181, bead nexus-f0r8p.3): bypasses the
     * server-side existence-partition entirely so every chunk in the batch is
     * re-embedded, even if its chash already has a stored vector. Wired from the
     * client {@code --force} path and the deprecated
     * {@code NX_UPSERT_SKIP_EXISTING=0} escape — the rare model-drift-within-a-
     * collection recompute, and the escape for the (0%-hit) first-index path so
     * it never pays for the existence SELECT with no offsetting benefit. Ignored
     * on the vector-passthrough branch below ({@code embeddings} supplied) — that
     * path already skips the existence check unconditionally.
     *
     * <p>Server-side (Postgres/service-mode) only: this endpoint and
     * {@link dev.nexus.service.vectors.PgVectorRepository} are the sole owners of
     * the embed-skip optimization {@code force_re_embed} bypasses. The Python
     * client's local/Chroma-mode path ({@code T3Database.upsert_chunks} /
     * {@code upsert_chunks_with_embeddings}) accepts {@code force_re_embed} for
     * signature parity with {@code HttpVectorClient} (callers duck-type against
     * {@code IndexContext.db} regardless of mode) but treats it as a documented
     * no-op — local mode has no server-side existence-partition to bypass.
     *
     * <p>{@code delete_keys} (nexus-w94eo / nexus-y8xjh, optional): top-level
     * metadata keys stripped from each written row's STORED metadata before this
     * request's {@code metadatas} are merged on top. Every write here merges rather
     * than replacing, so a full-rewrite writer whose own normalize step drops a
     * sparse key as empty (a clean re-index's {@code quality_gate_overridden=False})
     * names the key here, or a stale value from an earlier write would outlive the
     * rewrite. A key the incoming row also carries lands with the incoming value.
     * Applies on every branch: the insert's {@code ON CONFLICT}, the have-vector
     * metadata-only refresh, and the vector-passthrough branch. Absent or empty
     * means nothing is stripped.
     *
     * <p>Response 200: {"upserted": N}
     */
    private void handleUpsertChunks(HttpExchange ex, String method) throws IOException {
        requireMethod(ex, method, "POST");
        var repo   = requirePgRepo(ex);
        var tenant = requireTenant(ex);
        Map<String, Object> body = readBody(ex);
        coverage.noteBody(ex, body);
        String collection           = requireString(body, "collection");
        List<String> ids            = requireStringList(body, "ids");
        // RDR-180 (nexus-jxizy.7/.8): ONE strict tier — chunk ids ARE
        // chashes, the full-digest 64-hex form, parsed through the type so a
        // wrong-width id 400s with its index BEFORE the embed + transaction.
        // The byte[16]-era length-only tolerance (Chroma-era arbitrary
        // 32-char external ids) is retired: post-rekey every surviving row
        // id is a real 32-byte digest, and PgVectorServingContractTest now
        // proves the REJECTION of the old tolerated shape.
        for (int i = 0; i < ids.size(); i++) {
            dev.nexus.service.db.Chash.requireCanonical(ids.get(i), "ids[" + i + "]");
        }
        List<String> documents      = requireStringList(body, "documents");
        List<Map<String, Object>> metadatas = optMetadataList(body, "metadatas", ids.size());
        List<float[]> embeddings = optEmbeddingsList(body, "embeddings");
        boolean forceReEmbed = Boolean.TRUE.equals(body.get("force_re_embed"));
        List<String> deleteKeys = optStringList(body, "delete_keys");
        if (deleteKeys == null) deleteKeys = List.of();

        if (ids.size() != documents.size()) {
            throw new IllegalArgumentException(
                    "ids length " + ids.size() + " != documents length " + documents.size());
        }

        if (observeChunkKeys(ex, tenant, collection, "upsert-chunks", metadatas, ids.size())) return;
        if (embeddings != null) {
            // Same-model vector PASSTHROUGH (nexus-hxry2): store the supplied vectors
            // verbatim, no embedder call (token usage 0). Dimension is validated
            // against the dispatched table inside the repository (fail loud).
            // force_re_embed is irrelevant here (see javadoc above) — never threaded
            // into upsertChunksWithVectors, which has no such parameter.
            if (embeddings.size() != ids.size()) {
                throw new IllegalArgumentException(
                        "embeddings length " + embeddings.size() + " != ids length " + ids.size());
            }
            repo.upsertChunksWithVectors(tenant, collection, ids, documents, embeddings, metadatas,
                    deleteKeys, ownershipGuard(ex, "upsert-chunks"));
            emitTokenUsage(ex, 0L);
            HttpUtil.send(ex, 200, json(Map.of("upserted", ids.size(), "tokens", 0)));
            return;
        }

        var upsertResult = repo.upsertChunksWithTokens(
                tenant, collection, ids, documents, metadatas, forceReEmbed, deleteKeys,
                ownershipGuard(ex, "upsert-chunks"));
        // Emit token count from the doc-embedding call (bead nexus-ehc4q).
        emitTokenUsage(ex, upsertResult.tokens());
        HttpUtil.send(ex, 200, json(Map.of("upserted", ids.size())));
    }

    /**
     * POST /v1/vectors/upsert-reference-only: RETIRED (RDR-223 Phase 3 Step 2, nexus-z0o2p.24).
     *
     * <p>The route wrote a chunk with no manifest row, which is the ownerless write this phase
     * refuses everywhere, and it could never write a NEW chunk once the refusal applied (the
     * manifest FK wants the chunk first, the refusal wants the manifest first). It had no client
     * caller, and the production edge log showed no request to it in its whole life (Sam,
     * 2026-10-01, WAF logs 2026-07-03 to 2026-10-01). 410 Gone, as {@code ChashHandler} answers its retired
     * routes; a reference-only chunk, if RDR-169 G4 is ever built, is written through the combined
     * routes.
     */
    private void handleUpsertReferenceOnlyGone(HttpExchange ex) throws IOException {
        HttpUtil.send(ex, 410, json(Map.of(
            "error", "POST /v1/vectors/upsert-reference-only is retired: it wrote chunks no document owns. "
                + "Write chunks and their manifest rows together through POST /v1/catalog/manifest/write_many "
                + "and POST /v1/catalog/manifest/append")));
    }

    /**
     * POST /v1/vectors/store-put: RETIRED (nexus-nt76j).
     *
     * <p>The single-chunk put had no caller left once RDR-223 Phase 3.3 moved every note writer onto
     * the combined chunk-plus-owner write, and the engine already refused its ownerless writes. No
     * client from v7.68.0 on sends it; an older one does, so the answer is 410 Gone with the fix named,
     * as {@link #handleUpsertReferenceOnlyGone} answers its retired route, not the default arm's bare 404.
     */
    private void handleStorePutGone(HttpExchange ex) throws IOException {
        HttpUtil.send(ex, 410, json(Map.of(
            "error", "POST /v1/vectors/store-put is retired: the single-chunk put wrote chunks no document owns. "
                + "Upgrade conexus (v7.68.0 or later writes chunks and their manifest rows together through "
                + "POST /v1/catalog/manifest/write_many and POST /v1/catalog/manifest/append) and restart "
                + "long-lived nx-mcp and Claude Code sessions so they stop running the old client")));
    }

    /**
     * POST /v1/vectors/search  (also: /query — same logic)
     *
     * <p>Request:
     * <pre>
     * {
     *   "query":       "search text",
     *   "collections": ["name1", "name2", ...],
     *   "n_results":   10,                    // optional, default 10
     *   "where":       {"key": "val"}         // optional metadata filter
     * }
     * </pre>
     *
     * <p>Response 200: [{"id","content","distance","collection","retention", ...metadata}]
     *
     * <p><b>Section labels (nexus-tko2w, additive).</b> A {@code where} naming {@code section_title},
     * {@code section_type} or {@code page_number} is answered per (document, position) from the catalog
     * manifest, not from the shared chunk row (whose copy is the last writer's). A chunk held by several
     * documents comes back once for each document whose label passes the filter, and those rows carry
     * {@code doc_id}, {@code position} and that document's own labels; the limit applies after that
     * expansion; with {@code include_source_uri} each of those rows carries its own document's URI, on {@code
     * /hybrid-search} as on the other two routes. A manifest row whose {@code labels_written} is true is
     * authoritative (an empty label is "none here"); only a legacy row falls back to the chunk row's label.
     * A request without those keys is unchanged. Same behavior on {@code /search-per-collection} and {@code
     * /hybrid-search}. See {@code ManifestLabelStage}.
     *
     * <p><b>{@code chash_allow} (nexus-jypmj, RDR-232, additive).</b> An optional array of chunk hashes (64 lowercase
     * hex each, at most {@link #MAX_CHASH_ALLOW} distinct after de-duplication). With it the search returns only
     * rows whose chash is in the set, within the requested collections and the tenant's RLS, ranked by exact distance
     * over those rows (never the HNSW index, so it cannot lose recall); {@code n_results} and every other field behave
     * as without it. An empty array returns no rows; a malformed value or too many is a 400 naming the field; absent
     * (or JSON null) is the search as it always was. The same field is served by {@code /hybrid-search} (a row must be
     * in the set AND pass the text gate) and {@code /search-per-collection} (both arms). {@code GET /version}
     * advertises {@code vector_search_chash_allow_supported}: an engine without it ignores the key and answers an
     * unrestricted search.
     *
     * <p>{@code retention} ({@code "full"} or {@code "reference-only"}, RDR-169 Phase B
     * fix round 1, Gap 2) and a nullable {@code content} are additive — existing consumers
     * that ignore the two new fields see the same shape they always have. A
     * {@code retention="reference-only"} row's {@code content} is {@code null}.
     *
     * <p>Optional: {@code "include_source_uri": true} gates a catalog JOIN to populate
     * {@code source_uri} on each row. Default false — omits the field entirely so default
     * callers pay zero JOIN cost (RDR-169 G5, bead nexus-jkv85).
     */
    private void handleSearch(HttpExchange ex, String method) throws IOException {
        requireMethod(ex, method, "POST");
        var repo   = requirePgRepo(ex);
        var tenant = requireTenant(ex);
        Map<String, Object> body = readBody(ex);
        String queryText              = requireString(body, "query");
        List<String> collections      = requireStringList(body, "collections");
        int nResults                  = optInt(body, "n_results", 10);
        Map<String, Object> where     = optMap(body, "where");
        boolean includeSourceUri      = optBool(body, "include_source_uri", false);
        byte[][] chashAllow           = optChashAllow(body);
        boolean excludeSensitive      = optExcludeSensitive(body);

        var searchResult = repo.searchWithTokens(tenant, queryText, collections, nResults, where,
                                                 includeSourceUri, chashAllow, excludeSensitive);
        sendSearchResult(ex, body, queryText, searchResult);
        admitToQueryRing(tenant, searchResult.queryVector());
    }

    /**
     * POST /v1/vectors/search-per-collection (nexus-tu8wp.1): per-collection top-K over ONE
     * embedding model group, merged and ranked server-side. Replaces the client's
     * batch-and-over-fetch fan-out of {@code /search}, which a dense collection could crowd a small
     * one out of.
     *
     * <p>Request:
     * <pre>
     * {
     *   "query":              "search text",
     *   "collections":        ["name1", ...],   // one embedding model, at most 256
     *   "per_collection_k":   40,               // 1..300, each collection's own top-K
     *   "limit":              300,              // 1..1200, global cut after the merge
     *   "thresholds":         {"name1": 0.45, "name2": null},  // optional; keys must be in collections
     *   "where":              {"key": "val"},   // optional, applied in every collection's arm
     *   "include_source_uri": false,
     *   "include_embeddings": false,            // optional; each row then carries its stored vector, see below
     *   "embeddings_limit": 300,                // optional, with include_embeddings: only the first N rows keep the vector
     *   "rerank":             false,            // optional; then limit must be &lt;= 1000
     *   "rerank_top_k":       null,             // optional; requires rerank
     *   "rerank_max_candidates": null,          // optional; requires rerank; score at most this many rows
     *   "content_chars": 300,                   // optional (nexus-tao37); cap each row's text at N code points
     *   "lexical": false,                       // optional (nexus-xd2rc); add each collection's text-gated rows, see below
     *   "topic_route": {"mode": "top1",         // optional (nexus-7fku2.1.3, RDR-134); route through topics, see below
     *                   "width": 0.1,           // "band" only, required there, >= 0: similarity within the nearest topic's
     *                   "min_coverage": 0.9,    // optional, 0..1, default 0.9: the coverage a collection needs to be routed
     *                   "collections": [...]}   // optional; the collections to route, each also in collections
     * }
     * </pre>
     *
     * <p>Response 200, always an object (the route has no legacy shape to preserve):
     * <pre>
     * {
     *   "results": [ ...the /search row shape, at most limit rows... ],
     *   "per_collection": [{"collection", "raw_count", "dropped", "min_raw_distance",
     *                       "min_dropped_distance", "error", "error_kind",
     *                       "topic_route_status", "topic_route_min_coverage", "topic_route_error",
     *                       "topic_route_coverage", "topic_route_topics"}, ...],   // the last five keys only with topic_route, see below
     *   "per_collection_k": 40,   // echo
     *   "limit": 300,             // echo
     *   // when rerank: rerank_degraded / rerank_model / rerank_error, as on /search
     *   // when include_embeddings: "embedding_encoding": "f32-le-b64", "embedding_dim": 1024
     * }
     * </pre>
     * <p><strong>{@code include_embeddings} (nexus-92q1p).</strong> Opt-in, default {@code false}: the response is
     * then byte-identical to before. When {@code true}, after the merge and the {@code limit} cut each result
     * row gains {@code "embedding_b64"}: its stored vector as base64 of {@code embedding_dim} little-endian
     * IEEE 754 binary32 components (4 x {@code embedding_dim} bytes), read by one by-id statement over the
     * survivors. The envelope states {@code embedding_encoding} and {@code embedding_dim} (both present when
     * the request asked, even for zero rows), so a client detects an engine that ignored the field by their
     * absence. A row whose vector could not be read (deleted since the search) has no {@code embedding_b64}.
     *
     * <p>{@code X-Nexus-Usage-Tokens} and {@code X-Nexus-Skipped-Collections} are emitted as on
     * {@code /search}. A row is dropped by its collection's threshold when
     * {@code distance > threshold}. A collection that returned no rows for a reason of its own is
     * reported in its {@code per_collection} entry, {@code error} (human text) beside
     * {@code error_kind} (a stable value), and the others are served. The {@code error_kind}
     * values are {@code dimension_mismatch}, {@code unsupported_dimension},
     * {@code statement_timeout} (the collection's statement hit the search bound) and
     * {@code fanout_budget_exhausted} (the fan-out's aggregate wall budget,
     * {@code NX_SEARCH_FANOUT_BUDGET_MS}, default 25 s, was spent before or while it ran);
     * {@code error} and {@code error_kind} are both {@code null} for a collection that answered. Pool or admission exhaustion, an expired
     * request budget and any other transient database failure fail the whole request with 503.
     *
     * <p><strong>{@code topic_route} (nexus-7fku2.1.3, RDR-134 Step 3).</strong> Optional. For each collection it names
     * (all of the request's when {@code collections} is absent; none when it is present and empty, which is
     * byte-identical to no {@code topic_route}), the engine ranks the collection's topic centroids against the query
     * vector it already computed, keeps the nearest topic ({@code top1}) or every topic within {@code width}
     * similarity of it ({@code band}), and searches the collection's chunks assigned to those topics, with the same
     * k, thresholds and sensitivity exclusion as the unscoped search. Merging is unchanged. A collection the route does
     * not name is searched unscoped. Each {@code per_collection} entry then carries {@code topic_route_status}:
     * {@code routed}; {@code no_topics} (no centroids, no chunks, coverage below {@code min_coverage} (0.9 unless the
     * request sets it), or the coverage reading or the centroid ranking unavailable: searched unscoped);
     * {@code fallback} (the kept topics returned no rows, or the topic search failed: searched unscoped);
     * {@code skipped} (not named, a code collection (never routed, named or not), or the request carries
     * {@code chash_allow} or {@code where}, which are never routed). The status key is absent for a collection whose
     * {@code error} is set: it is never {@code skipped} then. {@code topic_route_min_coverage} echoes the
     * {@code min_coverage} used on every entry that carries a status. Three more keys are additive, each only when it has a value:
     * {@code topic_route_error}, a short text (what failed, SQLSTATE, root cause class; no SQL) when the route degraded
     * the collection because the coverage reading, the centroid ranking or the topic search failed;
     * {@code topic_route_coverage}, the coverage ratio the route read, when the collection has centroids and chunks (so
     * for {@code routed}, {@code fallback} and a {@code no_topics} that had a taxonomy); and {@code topic_route_topics},
     * the number of topics kept, when the centroid ranking ran. None of the five keys appears when {@code topic_route}
     * is absent or its {@code collections} list is empty: the response is byte-identical then.
     *
     * <p>The zero-row fallback is judged before the threshold: a routed search that returned rows is {@code routed} even
     * when the {@code thresholds} then drop every one (no rows, {@code dropped == raw_count}, no unscoped retry); only
     * a routed search with no rows at all is {@code fallback}.
     *
     * <p>A routed row is the row an unscoped search returns for the chunk. A routed collection's
     * {@code min_raw_distance} is the nearest distance within its routed subset, not the collection's nearest, and a
     * routed collection does not take part in choosing the recall canary's query-ring arm.
     *
     * <p><strong>Which route failures degrade, and which do not.</strong> A coverage lookup that throws or answers
     * nothing, a coverage count or centroid ranking cut by its bound, and a centroid ranking that fails otherwise
     * degrade the collection to {@code no_topics}, searched unscoped. A topic search that fails, a statement timeout
     * under the search bound included, degrades it to {@code fallback}. These never fail the request. They do not
     * degrade: a spent fan-out budget (before a stage, or a topic-search statement cut by the fan-out bound) is isolated
     * to the collection as {@code fanout_budget_exhausted}, as for an unrouted arm, with no status; and an expired
     * request budget (before a stage, or a statement cut by the request bound), pool or admission exhaustion and any
     * other transient database failure (SQLSTATE class 08, 53, 57P, 40001, 40P01, 55P03) fail the whole request with 503,
     * except inside the coverage count, whose lookup treats any failure as no coverage ({@code no_topics}).
     * A bad {@code mode}, a {@code band} without a numeric {@code width} {@code >= 0}, a {@code min_coverage} not a
     * number from 0 to 1, or a {@code collections} name that is not in the request is a 400.
     * {@code GET /version} reports {@code vector_topic_route_supported} (nexus-7fku2.1.4).
     *
     * <p><strong>The other request fields</strong> (nexus-7fku2.1.4). {@code chash_allow} and a metadata {@code where}
     * leave the whole request unrouted (every collection {@code skipped}); {@code thresholds} drop routed rows as
     * they drop unscoped ones; {@code lexical} is not routed (each collection's lexical arm runs as it always does and
     * its rows merge as today); {@code limit} cuts the merged rows before enrichment, {@code rerank}, {@code rerank_top_k}
     * and {@code rerank_max_candidates} act on the merged rows, and {@code include_embeddings}, {@code embeddings_limit},
     * {@code content_chars} and {@code include_source_uri} act on the enriched rows, routed and unscoped alike; and
     * {@code sensitivity: "exclude"} is applied inside the
     * routed search and inside its unscoped fallback.
     *
     * <p><strong>Rerank semantics.</strong> The rerank stage runs once over the merged rows (at
     * most {@code limit}), not once per batch of a client fan-out, so a row beyond the distance
     * cut can no longer be rescued by rerank. Accepted in the design of record (T2
     * {@code nexus/design-tu8wp-engine-per-collection-topk-2026-10-04-part2}, Q3).
     *
     * <p><strong>{@code lexical} (nexus-xd2rc).</strong> Opt-in, default {@code false}: the response is then
     * byte-identical to before. When {@code true}, each collection also runs the {@code /hybrid-search} text-gated
     * statement as its own arm (top-{@code per_collection_k} by vector distance among the rows the text gate
     * admits), through the same workers, arm gate and bounds as the vector arms. Its rows are unioned in: a row
     * both arms returned keeps its vector copy, and a lexical row is exempt from its collection's threshold and
     * from the {@code limit} cut, so {@code results} can hold more than {@code limit} rows (the lexical rows the
     * vector rows do not hold follow them, best first, before any rerank). With {@code rerank} those extra rows are
     * scored in calls of their own, not capped by {@code rerank_max_candidates}, and ordered with the vector rows
     * by score ({@link RerankStage#applyUnion}). The envelope echoes {@code "lexical": true}, so a client detects an
     * engine that ignored the field by its absence, and each {@code per_collection} entry gains
     * {@code lexical_count}, {@code lexical_ids} (every id the collection's lexical arm returned, all of them in
     * {@code results}; empty when the collection failed), {@code lexical_error} and {@code lexical_error_kind}
     * (the {@code error_kind} values). {@code raw_count}, {@code dropped} and the distances stay the vector
     * arm's.
     */
    private void handleSearchPerCollection(HttpExchange ex, String method) throws IOException {
        requireMethod(ex, method, "POST");
        var repo   = requirePgRepo(ex);
        var tenant = requireTenant(ex);
        Map<String, Object> body = readBody(ex);
        String queryText          = requireString(body, "query");
        List<String> collections  = requireStringList(body, "collections");
        for (String c : collections) {
            if (c.isBlank()) {
                throw new IllegalArgumentException("field 'collections' must not contain a blank name");
            }
        }
        int perK                  = requireInt(body, "per_collection_k");
        int limit                 = requireInt(body, "limit");
        Map<String, Double> thresholds = optThresholds(body, "thresholds");
        Map<String, Object> where = optMap(body, "where");
        boolean includeSourceUri  = optBool(body, "include_source_uri", false);
        boolean includeEmbeddings = optBool(body, "include_embeddings", false);
        Integer embeddingsLimit   = optInteger(body, "embeddings_limit");
        if (embeddingsLimit != null && embeddingsLimit < 1) {
            throw new IllegalArgumentException("field 'embeddings_limit' must be at least 1, got " + embeddingsLimit);
        }
        boolean rerank            = optBool(body, "rerank", false);
        Integer rerankTopK        = optInteger(body, "rerank_top_k");
        if (!rerank && rerankTopK != null) {
            throw new IllegalArgumentException(
                    "rerank_top_k requires \"rerank\": true — set both or neither");
        }
        Integer rerankMaxCandidates = optRerankMaxCandidates(body, rerank);
        boolean lexical             = optBool(body, "lexical", false);
        byte[][] chashAllow         = optChashAllow(body);
        boolean excludeSensitive    = optExcludeSensitive(body);
        var topicRoute              = dev.nexus.service.vectors.TopicRoute.parse(body.get("topic_route"), collections,
            taxonomyCoverage == null ? (t, c, ms) -> java.util.Optional.empty() : taxonomyCoverage::lookup);
        Integer contentChars        = optInteger(body, "content_chars");
        if (contentChars != null && contentChars < 1) {
            throw new IllegalArgumentException("field 'content_chars' must be at least 1, got " + contentChars);
        }
        if (rerank && limit > dev.nexus.service.vectors.VoyageReranker.MAX_DOCS_PER_REQUEST) {
            throw new IllegalArgumentException("rerank scores at most "
                    + dev.nexus.service.vectors.VoyageReranker.MAX_DOCS_PER_REQUEST
                    + " rows, but limit is " + limit + " — lower limit or drop rerank");
        }

        long handlerStartNanos = System.nanoTime();
        var result = repo.searchPerCollection(tenant, queryText, collections, perK, limit,
                                              thresholds, where, includeSourceUri, includeEmbeddings, lexical,
                                              chashAllow, excludeSensitive, topicRoute);
        long repoMs = (System.nanoTime() - handlerStartNanos) / 1_000_000L;
        emitTokenUsage(ex, result.tokens());
        emitSkippedCollections(ex, result.skippedCollections());

        Map<String, Object> envelope = new LinkedHashMap<>();
        if (rerank) {
            envelope.putAll(rerankStage.applyUnion(queryText, result.rows(), result.lexicalRows(), rerankTopK,
                    rerankMaxCandidates, dev.nexus.service.vectors.VoyageReranker.MAX_DOCS_PER_REQUEST));
        } else if (result.lexicalRows().isEmpty()) {
            envelope.put("results", result.rows());
        } else {
            List<Map<String, Object>> union = new ArrayList<>(result.rows().size() + result.lexicalRows().size());
            union.addAll(result.rows());
            union.addAll(result.lexicalRows());
            envelope.put("results", union);
        }
        List<Map<String, Object>> perCollection = new ArrayList<>(result.perCollection().size());
        for (int i = 0; i < result.perCollection().size(); i++) {
            var stat = result.perCollection().get(i);
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("collection", stat.collection());
            m.put("raw_count", stat.rawCount());
            m.put("dropped", stat.dropped());
            m.put("min_raw_distance", stat.minRawDistance());
            m.put("min_dropped_distance", stat.minDroppedDistance());
            m.put("error", stat.error());
            m.put("error_kind", stat.errorKind() == null ? null : stat.errorKind().wire());
            // RDR-134 Step 3: each key only when the route has something to say about the collection
            if (stat.routeStatus() != null) {
                m.put("topic_route_status", stat.routeStatus());
                m.put("topic_route_min_coverage", topicRoute.minCoverage()); // the threshold the status was decided at
            }
            if (stat.routeError() != null) {
                m.put("topic_route_error", stat.routeError());
            }
            if (stat.routeCoverage() != null) {
                m.put("topic_route_coverage", stat.routeCoverage());
            }
            if (stat.routeTopics() != null) {
                m.put("topic_route_topics", stat.routeTopics());
            }
            if (lexical) {
                var lex = result.lexical().get(i);
                m.put("lexical_count", lex.count());
                m.put("lexical_ids", lex.ids());
                m.put("lexical_error", lex.error());
                m.put("lexical_error_kind", lex.errorKind() == null ? null : lex.errorKind().wire());
            }
            perCollection.add(m);
        }
        if (includeEmbeddings && embeddingsLimit != null && envelope.get("results") instanceof List<?> finalRows) {
            // nexus-92q1p review L6: the vectors were read for every surviving row, before the rerank. The
            // caller keeps only its first N in the final order, so the rest do not travel.
            for (int i = embeddingsLimit; i < finalRows.size(); i++) {
                if (finalRows.get(i) instanceof Map<?, ?> row) {
                    row.remove(PgVectorRepository.EMBEDDING_ROW_KEY);
                }
            }
        }
        if (contentChars != null && envelope.get("results") instanceof List<?> finalRows) {
            // nexus-tao37: after the rerank, which scores the full text. A default MCP search shows 200-300
            // characters of a 10-row page from this pool; the full text was about half of every response.
            for (Object o : finalRows) {
                if (o instanceof Map<?, ?> row && row.get("content") instanceof String text) {
                    @SuppressWarnings("unchecked")
                    Map<String, Object> mutable = (Map<String, Object>) row;
                    mutable.put("content", capCodePoints(text, contentChars));
                }
            }
        }
        envelope.put("per_collection", perCollection);
        envelope.put("per_collection_k", perK);
        envelope.put("limit", limit);
        if (lexical) {
            envelope.put("lexical", true);
        }
        if (contentChars != null) {
            envelope.put("content_chars", contentChars);
        }
        if (includeEmbeddings) {
            envelope.put("embedding_encoding", PgVectorRepository.EMBEDDING_ENCODING);
            envelope.put("embedding_dim", result.embeddingDim());
        }
        long serializeStartNanos = System.nanoTime();
        String envelopeBody = json(envelope);
        long serializeMs = (System.nanoTime() - serializeStartNanos) / 1_000_000L;
        HttpUtil.send(ex, 200, envelopeBody);
        admitToQueryRing(tenant, result.queryVector());
        // nexus-mz9jv: the request's total beside the search_per_collection line's split (query embed, fan-out,
        // enrich, embedding fill): repo_ms covers those, the rest of handler_ms is rerank, serialisation, the write.
        log.info("event=search_per_collection_request collections={} rows={} bytes={} repo_ms={} serialize_ms={} "
                 + "handler_ms={}", collections.size(), result.rows().size() + result.lexicalRows().size(),
                 envelopeBody.length(), repoMs,
                 serializeMs, (System.nanoTime() - handlerStartNanos) / 1_000_000L);
    }

    /**
     * Shared tail of the five multi-collection search handlers: emit the
     * query-embedding token count (bead nexus-ehc4q) and the skipped-collections
     * header (RDR-204 Phase 2 fix round 2, nexus-ft04v.16 fix round 2, S1), then
     * either the bare-array envelope (unchanged legacy shape) or — when the caller
     * opted in with {@code rerank=true} — the {@link RerankStage} object envelope
     * (RDR-188 bead nexus-9o6y2.2). A {@code rerank_top_k} without
     * {@code rerank=true} is a caller error (400), not a silently ignored field.
     *
     * <p><strong>Coordinator design change (RDR-204 Phase 2 fix round 2, second
     * pass):</strong> {@link PgVectorRepository.Tokened#skippedCollections()} is
     * carried in the {@link #SKIPPED_COLLECTIONS_HEADER} response header, NEVER
     * the body. The shipped 7.37.0 client (verified against
     * {@code http_vector_client.py}) unwraps an object envelope only when
     * {@code rerank} was requested; with rerank off it treats the payload as the
     * bare list, so a body-level {@code skipped_collections} field would have
     * broken every non-rerank caller in EXACTLY the stale-cache-race window this
     * mechanism exists to degrade gracefully through. A header is inert to an old
     * client and requires zero body-shape branching — one channel, every route,
     * every case, body byte-identical to before this feature existed.
     */
    private void sendSearchResult(HttpExchange ex, Map<String, Object> body, String queryText,
                                  PgVectorRepository.Tokened<List<Map<String, Object>>> result)
            throws IOException {
        sendSearchResult(ex, body, queryText, result, false);
    }

    /**
     * @param honourRerankSkipIds true only for {@code /hybrid-search}: the {@code rerank_skip_ids} field is read
     *                            and validated there. On the other four routes it stays unread, as any field they
     *                            do not take is.
     */
    private void sendSearchResult(HttpExchange ex, Map<String, Object> body, String queryText,
                                  PgVectorRepository.Tokened<List<Map<String, Object>>> result,
                                  boolean honourRerankSkipIds)
            throws IOException {
        emitTokenUsage(ex, result.tokens());
        emitSkippedCollections(ex, result.skippedCollections());
        boolean rerank     = optBool(body, "rerank", false);
        Integer rerankTopK = optInteger(body, "rerank_top_k");
        if (!rerank && rerankTopK != null) {
            throw new IllegalArgumentException(
                    "rerank_top_k requires \"rerank\": true — set both or neither");
        }
        Integer rerankMaxCandidates = optRerankMaxCandidates(body, rerank);
        Set<String> rerankSkipIds = honourRerankSkipIds ? optRerankSkipIds(body, rerank) : null;
        Object payload = rerank ? rerankStage.applySkipping(queryText, result.value(), rerankTopK,
                                                            rerankMaxCandidates, rerankSkipIds)
                                : result.value();
        HttpUtil.send(ex, 200, json(payload));
    }

    /**
     * POST /v1/vectors/hybrid-search — RDR-155 Phase 3 (bead nexus-eap5l).
     *
     * <p>The pgvector hybrid fusion query (tsvector + pg_trgm text gate, vector rank).
     * Request body matches /search:
     * {@code {"query": "...", "collections": [...], "n_results": 10, "where": {...}}}.
     * Optional {@code "include_source_uri": true} gates the catalog JOIN (RDR-169 G5).
     */
    private void handleHybridSearch(HttpExchange ex, String method) throws IOException {
        requireMethod(ex, method, "POST");
        var repo   = requirePgRepo(ex);
        var tenant = requireTenant(ex);
        Map<String, Object> body = readBody(ex);
        String queryText          = requireString(body, "query");
        List<String> collections  = requireStringList(body, "collections");
        int nResults              = optInt(body, "n_results", 10);
        Map<String, Object> where = optMap(body, "where");
        boolean includeSourceUri  = optBool(body, "include_source_uri", false);
        byte[][] chashAllow       = optChashAllow(body);
        boolean excludeSensitive  = optExcludeSensitive(body);

        var hybridResult = repo.hybridSearchWithTokens(tenant, queryText, collections, nResults, where,
                                                       includeSourceUri, chashAllow, excludeSensitive);
        sendSearchResult(ex, body, queryText, hybridResult, true);
        admitToQueryRing(tenant, hybridResult.queryVector());
    }

    /**
     * POST /v1/vectors/search-metadata-scoped (RDR-156 P4, Decision 5).
     *
     * <p>The combined metadata-scoped query that retires the {@code query} MCP tool's
     * app-side catalog-routing dance. Request:
     * {@code {"query": "...", "collections": [...], "content_type": "...", "author": "...",
     * "year": 2024, "corpus": "...", "n_results": 10}} — any of content_type/author/year/
     * corpus may be omitted (no filter on that dimension). Returns document-level rows.
     *
     * <p>{@code where} (nexus-6pfgb.41): a label key ({@code section_type}, {@code section_title}, {@code
     * page_number}) or document key (title, author, {@code content_type}, tags, the bib ids and the catalog-meta keys)
     * the engine can compile is answered per OWNING DOCUMENT from the catalog, so a chunk two documents hold returns
     * for the one that passes; every other key is JSONB containment on the chunk row. An operator or operand the
     * answered keys refuse (an unknown operator, a non-scalar operand) is a 400, as on plain search; it used to match
     * nothing.
     */
    private void handleSearchMetadataScoped(HttpExchange ex, String method) throws IOException {
        requireMethod(ex, method, "POST");
        var repo   = requirePgRepo(ex);
        var tenant = requireTenant(ex);
        Map<String, Object> body = readBody(ex);
        rejectChashAllow(body, "/search-metadata-scoped");
        boolean excludeSensitive = optExcludeSensitive(body);
        String queryText         = requireString(body, "query");
        List<String> collections = requireStringList(body, "collections");
        String contentType       = optString(body, "content_type");
        String author            = optString(body, "author");
        Integer year             = optInteger(body, "year");
        String corpus            = optString(body, "corpus");
        String subtree           = optString(body, "subtree");
        Map<String, Object> where = optMap(body, "where");
        int nResults             = optInt(body, "n_results", 10);

        var metaResult = repo.searchMetadataScopedWithTokens(
            tenant, queryText, collections, contentType, author, year, corpus,
            subtree, where, nResults, excludeSensitive);
        sendSearchResult(ex, body, queryText, metaResult);
        admitToQueryRing(tenant, metaResult.queryVector());
    }

    /**
     * POST /v1/vectors/search-topic-scoped (RDR-156 P4, Decision 5).
     *
     * <p>The combined topic-scoped query. Request:
     * {@code {"query": "...", "topic": "...", "collection": "...", "n_results": 10}}.
     * Chunk-level results (topic membership is chunk-keyed, nexus-sa14p).
     */
    private void handleSearchTopicScoped(HttpExchange ex, String method) throws IOException {
        requireMethod(ex, method, "POST");
        var repo   = requirePgRepo(ex);
        var tenant = requireTenant(ex);
        Map<String, Object> body = readBody(ex);
        rejectChashAllow(body, "/search-topic-scoped");
        boolean excludeSensitive = optExcludeSensitive(body);
        String queryText  = requireString(body, "query");
        String topicLabel = requireString(body, "topic");
        String collection = requireString(body, "collection");
        int nResults      = optInt(body, "n_results", 10);

        var topicResult = repo.searchTopicScopedWithTokens(tenant, queryText, topicLabel, collection, nResults,
                                                      excludeSensitive);
        sendSearchResult(ex, body, queryText, topicResult);
        admitToQueryRing(tenant, topicResult.queryVector());
    }

    /**
     * POST /v1/vectors/search-graph-hop (RDR-156 P4 follow-on, Decision 5, bead nexus-houg9).
     *
     * <p>The combined graph-hop query that retires the {@code query} tool's
     * {@code follow_links} app-side BFS dance. Request:
     * {@code {"query": "...", "seeds": [...], "collections": [...], "link_type": "cites",
     * "depth": 1, "direction": "both", "where": {...}, "n_results": 10}} — link_type may
     * be omitted (follow all edge types); direction defaults to "both"; depth defaults
     * to 1; where (bead nexus-7ndh3) is an optional equality map, same shape as {@code
     * /search-metadata-scoped}'s: a label or document key the engine can compile is answered per owning document
     * from the catalog (nexus-6pfgb.41), every other key is JSONB containment on the chunk row.
     * Document-level rows, each carrying the matched chunk's {@code chash}.
     */
    private void handleSearchGraphHop(HttpExchange ex, String method) throws IOException {
        requireMethod(ex, method, "POST");
        var repo   = requirePgRepo(ex);
        var tenant = requireTenant(ex);
        Map<String, Object> body = readBody(ex);
        rejectChashAllow(body, "/search-graph-hop");
        boolean excludeSensitive = optExcludeSensitive(body);
        String queryText         = requireString(body, "query");
        List<String> seeds       = requireStringList(body, "seeds");
        List<String> collections = requireStringList(body, "collections");
        String linkType          = optString(body, "link_type");
        int depth                = optInt(body, "depth", 1);
        String direction         = optString(body, "direction");
        if (direction == null) direction = "both";
        Map<String, Object> where = optMap(body, "where");
        int nResults             = optInt(body, "n_results", 10);

        var graphResult = repo.searchGraphHopWithTokens(
            tenant, queryText, seeds, collections, linkType, depth, direction, where, nResults, excludeSensitive);
        sendSearchResult(ex, body, queryText, graphResult);
        admitToQueryRing(tenant, graphResult.queryVector());
    }

    /**
     * POST /v1/vectors/search-aspect-scoped (RDR-156 Decision 5, bead nexus-ubnwk).
     *
     * <p>The combined aspect-filtered query that retires the {@code search} +
     * {@code operator_filter(source="aspects")} app-side two-step for the case where
     * the aspect predicate is selective. Request:
     * {@code {"query": "...", "collections": [...], "field": "proposed_method",
     * "pattern": "gradient descent", "min_confidence": 0.5, "where": {...},
     * "n_results": 10}} — field/pattern/min_confidence/where may all be omitted (no
     * filter on that dimension). {@code field}, when present, must be one of
     * {@link PgVectorRepository#ASPECT_SCOPED_FIELD_ALLOWLIST} — an unrecognized value
     * 400s here, before the SQL function is ever called (the function's own CASE
     * fallthrough is a second, independent line of defense, not the primary contract).
     * Returns document-level rows, same envelope as {@code /search-metadata-scoped}; {@code where} is read the way
     * that route reads it (nexus-6pfgb.41): label and document keys per owning document from the catalog, other keys
     * as chunk-row containment, a refused operator a 400.
     */
    private void handleSearchAspectScoped(HttpExchange ex, String method) throws IOException {
        requireMethod(ex, method, "POST");
        var repo   = requirePgRepo(ex);
        var tenant = requireTenant(ex);
        Map<String, Object> body = readBody(ex);
        rejectChashAllow(body, "/search-aspect-scoped");
        boolean excludeSensitive = optExcludeSensitive(body);
        String queryText         = requireString(body, "query");
        List<String> collections = requireStringList(body, "collections");
        String field             = optString(body, "field");
        String pattern           = optString(body, "pattern");
        Double minConfidence     = optDoubleOrNull(body, "min_confidence");
        Map<String, Object> where = optMap(body, "where");
        int nResults              = optInt(body, "n_results", 10);
        if (field != null && !PgVectorRepository.ASPECT_SCOPED_FIELD_ALLOWLIST.contains(field)) {
            throw new IllegalArgumentException(
                "unknown aspect field '" + field + "' - must be one of "
                + PgVectorRepository.ASPECT_SCOPED_FIELD_ALLOWLIST);
        }

        var aspectResult = repo.searchAspectScopedWithTokens(
            tenant, queryText, collections, field, pattern, minConfidence, where, nResults, excludeSensitive);
        sendSearchResult(ex, body, queryText, aspectResult);
        admitToQueryRing(tenant, aspectResult.queryVector());
    }

    /**
     * POST /v1/vectors/get
     *
     * <p>Incremental-sync staleness check for the Python {@code _ServiceCollectionStub}
     * (RDR-152 Seam B nexus-gmiaf.22): doc_indexer queries existing chunks by
     * {@code source_key} / {@code content_hash} without fetching the full collection.
     * Plain-equality predicates only (the staleness check's shape).
     *
     * <p>Request:
     * <pre>
     * {
     *   "collection": "...",
     *   "where":      {"source_key": "..."},  // optional plain-equality metadata filter
     *   "include":    ["metadatas"],    // optional, ignored for content shape — always
     *                                   // returns ids+docs+metadatas (P4a.2 decision,
     *                                   // recorded on nexus-1k8s1); still checked against
     *                                   // include_non_live (see below)
     *   "limit":      10,              // optional, default 10
     *   "offset":     0,              // optional, default 0
     *   "include_non_live": false     // RDR-192 Step 5 amendment (nexus-wbfpw.10):
     *                                   // physical where-scan, ignoring live(c) — envelope
     *                                   // becomes {"ids":[...], "metadatas":[...]} ONLY,
     *                                   // never documents. 400 if "include" names
     *                                   // "documents"/"embeddings" alongside it.
     * }
     * </pre>
     *
     * <p>Response 200: {"ids":[...], "documents":[...], "metadatas":[...], "sensitives":[...]}, or, under
     * {@code include_non_live=true}, {"ids":[...], "metadatas":[...]} only.
     *
     * <p>{@code "sensitivity": "exclude"} (nexus-rfvyy.7.4, RDR-243; any other value is a 400, absent or null is the
     * read as it was) drops, inside the statement, every chunk with a live sensitive owner, on both branches.
     * {@code sensitives} is a list of booleans parallel to {@code ids}: true when any live owner of the chunk is
     * sensitive, from one batched lookup over the returned chashes.
     */
    private void handleGet(HttpExchange ex, String method) throws IOException {
        requireMethod(ex, method, "POST");
        var repo   = requirePgRepo(ex);
        var tenant = requireTenant(ex);
        Map<String, Object> body = readBody(ex);
        String collection              = requireString(body, "collection");
        Map<String, Object> where      = optMap(body, "where");
        // Deliberate: 10 is a genuine page-size default for this where-filtered
        // scan (not a truncation bug — see handleStoreGet's ids-branch default
        // below, nexus-hdx2u E1).
        int limit                      = optInt(body, "limit", 10);
        int offset                     = optInt(body, "offset", 0);
        boolean includeSourceUri       = optBool(body, "include_source_uri", false);
        boolean includeNonLive         = optBool(body, "include_non_live", false);
        boolean excludeSensitive       = optExcludeSensitive(body);

        if (rejectContentWithNonLive(ex, body, includeNonLive)) {
            return;
        }

        var result = repo.getWhere(tenant, collection, where, limit, offset, includeSourceUri, includeNonLive,
                                   excludeSensitive);
        HttpUtil.send(ex, 200, json(result));
    }

    /**
     * RDR-192 Step 5 amendment (nexus-wbfpw.10): {@code include_non_live} answers
     * physical presence/inventory, never content — refuse a request that asks for
     * both. Shared by {@link #handleGet} and {@link #handleGetAllMetadata}
     * (get-all-metadata never returns documents/embeddings either way, but a
     * caller naming them alongside {@code include_non_live} is a request this
     * handler cannot satisfy honestly, so it is refused the same way rather than
     * silently ignored).
     *
     * @return true if a 400 was sent (caller must return immediately)
     */
    private static boolean rejectContentWithNonLive(HttpExchange ex, Map<String, Object> body,
                                                      boolean includeNonLive) throws IOException {
        if (!includeNonLive) {
            return false;
        }
        Object includeRaw = body.get("include");
        if (includeRaw instanceof List<?> includeList) {
            for (Object item : includeList) {
                if ("documents".equals(item) || "embeddings".equals(item)) {
                    HttpUtil.send(ex, 400, "{\"error\":\"include_non_live cannot be combined "
                        + "with include of documents/embeddings\"}");
                    return true;
                }
            }
        }
        return false;
    }

    /**
     * POST /v1/vectors/get-all-metadata (nexus-duoak follow-up).
     *
     * <p>ids + metadata for EVERY chunk in a collection in ONE round trip —
     * collapses the ``ceil(chunk_count / 300)`` client round trips the
     * indexer's staleness-cache-build phase otherwise pays through paginated
     * {@code /v1/vectors/get} calls. No {@code documents} field (staleness
     * only needs metadata) and no pagination — see
     * {@link PgVectorRepository#getAllMetadata}.
     *
     * <p>Request: {"collection": "...", "where": {...}, "include_non_live": false}
     *   (where optional; include_non_live per the RDR-192 Step 5 amendment,
     *   nexus-wbfpw.10 — physical scan ignoring live(c), same envelope shape
     *   either way since this route never returns documents)
     * <p>Response 200: {"ids": [...], "metadatas": [...]}
     * <p>Response 422: row count exceeds {@link PgVectorRepository#GET_ALL_METADATA_MAX_ROWS}
     *   — caller falls back to paginated {@code /get}.
     */
    private void handleGetAllMetadata(HttpExchange ex, String method) throws IOException {
        requireMethod(ex, method, "POST");
        var repo   = requirePgRepo(ex);
        var tenant = requireTenant(ex);
        Map<String, Object> body = readBody(ex);
        String collection         = requireString(body, "collection");
        Map<String, Object> where = optMap(body, "where");
        boolean includeNonLive    = optBool(body, "include_non_live", false);

        if (rejectContentWithNonLive(ex, body, includeNonLive)) {
            return;
        }

        var result = repo.getAllMetadata(tenant, collection, where, includeNonLive);
        HttpUtil.send(ex, 200, json(result));
    }

    /**
     * POST /v1/vectors/store-get
     *
     * <p>Request:
     * <pre>
     * {
     *   "collection": "...",
     *   "ids":        ["...", ...],    // optional; if absent returns paginated
     *   "limit":      20,              // optional; default ids.size() when ids present (nexus-hdx2u E1), else 20
     *   "offset":     0               // optional, default 0
     * }
     * </pre>
     *
     * <p>Response 200: {"ids":[...], "documents":[...], "metadatas":[...], "sensitives":[...]}
     *
     * <p><strong>{@code include} (nexus-f3yqd):</strong> an optional array of {@code "documents"},
     * {@code "metadatas"} (and {@code "embeddings"}, accepted and never returned). Absent: the envelope above,
     * unchanged. Present, on the ids branch: the statement selects only the named columns (a metadata-only read
     * never detoasts {@code chunk_text}), and the envelope omits the key of a column it did not select. {@code
     * ids}, {@code count}, {@code chashes}, {@code spans} and {@code sensitives} are always returned. Any other
     * value, or a non-array, is 400. See {@link StoreGetProjection}. The {@code include_non_live} mode ignores it.
     *
     * <p>{@code "sensitivity": "exclude"} and the {@code sensitives} list behave as on {@link #handleGet}
     * (nexus-rfvyy.7.4, RDR-243): the ids branch (get-many) and the paginated branch both filter inside the
     * statement, so {@code limit}, {@code offset} and {@code count} are over the surviving rows.
     *
     * <p><strong>ids-branch cap (nexus-hdx2u E2):</strong> {@code ids} is capped at
     * {@value #MAX_BATCH_IDS} — 400 on oversize — same rationale and value as
     * {@code CatalogHandler.MAX_BATCH_DOC_IDS} (well under PostgreSQL's 32767-parameter
     * Bind-message hard limit).
     */
    private void handleStoreGet(HttpExchange ex, String method) throws IOException {
        requireMethod(ex, method, "POST");
        var repo   = requirePgRepo(ex);
        var tenant = requireTenant(ex);
        Map<String, Object> body = readBody(ex);
        String collection  = requireString(body, "collection");
        List<String> ids   = optStringList(body, "ids");
        // nexus-hdx2u E1: when ids is present, an ABSENT limit defaults to
        // ids.size() — a get-these-specific-rows fetch means "give me all N I
        // asked for", not an implicit page size. The historical fixed default
        // (20) silently truncated any larger batch with no signal (the client
        // half of this bead, C1, made the identical fix on the Python stub's
        // own separate default). The no-ids (paginated where-scan) branch
        // keeps a real page-size default — same as handleStoreList below.
        int defaultLimit   = (ids != null) ? ids.size() : 20;
        int limit          = optInt(body, "limit", defaultLimit);
        int offset         = optInt(body, "offset", 0);
        boolean includeSourceUri = optBool(body, "include_source_uri", false);
        boolean excludeSensitive = optExcludeSensitive(body);

        if (ids != null && ids.size() > MAX_BATCH_IDS) {
            HttpUtil.send(ex, 400, "{\"error\":\"too many ids (max " + MAX_BATCH_IDS + ")\"}");
            return;
        }

        // RDR-192 Step 5 amendment (nexus-wbfpw.10): include_non_live asks which ids
        // are physically stored, ignoring live(c). Ids and metadata, never content,
        // and only for an explicit ids list.
        if (optBool(body, "include_non_live", false)) {
            if (ids == null) {
                HttpUtil.send(ex, 400, "{\"error\":\"include_non_live requires ids\"}");
                return;
            }
            HttpUtil.send(ex, 200, json(repo.presentRows(tenant, collection, ids, excludeSensitive)));
            return;
        }

        // nexus-f3yqd: the ids branch selects only what `include` names (absent = every column, the envelope as
        // it was). A bad value is a 400 (IllegalArgumentException) here, whichever of the two calls below runs;
        // the paginated (no ids) branch then ignores a good one and keeps its full envelope. It is NOT a 400 under
        // include_non_live: that mode answered above, before this line, and never reads `include`.
        var projection = StoreGetProjection.parse(body.get("include"));

        // No ids → paginated full fetch (same envelope); getWhere with no
        // predicates is exactly that shape.
        var result = (ids == null)
                ? repo.getWhere(tenant, collection, null, limit, offset, includeSourceUri, false, excludeSensitive)
                : repo.get(tenant, collection, ids, limit, offset, includeSourceUri, excludeSensitive, projection);
        HttpUtil.send(ex, 200, json(result));
    }

    /**
     * POST /v1/vectors/get-embeddings (bead nexus-pebfx.7)
     *
     * <p>Request: {"collection": "...", "ids": ["...", ...]}
     * <p>Response 200: {"ids":[...], "embeddings":[[...], ...]} in request
     * order; missing ids omitted (Chroma parity — the Python caller detects
     * the count mismatch).
     */
    private void handleGetEmbeddings(HttpExchange ex, String method) throws IOException {
        requireMethod(ex, method, "POST");
        var repo   = requirePgRepo(ex);
        var tenant = requireTenant(ex);
        Map<String, Object> body = readBody(ex);
        String collection = requireString(body, "collection");
        List<String> ids  = optStringList(body, "ids");
        var result = repo.getEmbeddings(tenant, collection,
                                        ids == null ? List.of() : ids);
        HttpUtil.send(ex, 200, json(result));
    }

    /**
     * POST /v1/vectors/store-list
     *
     * <p>Request: {"collection": "...", "limit": 20, "offset": 0}
     * <p>Response 200: {"ids":[...], "metadatas":[...]}
     */
    private void handleStoreList(HttpExchange ex, String method) throws IOException {
        requireMethod(ex, method, "POST");
        var repo   = requirePgRepo(ex);
        var tenant = requireTenant(ex);
        Map<String, Object> body = readBody(ex);
        String collection = requireString(body, "collection");
        int limit         = optInt(body, "limit", 20);
        int offset        = optInt(body, "offset", 0);

        var result = repo.list(tenant, collection, limit, offset);
        HttpUtil.send(ex, 200, json(result));
    }

    /**
     * POST /v1/vectors/store-delete
     *
     * <p>ANTI-JOIN SCOPED (RDR-191 F10c fix, bead nexus-o8dil.5): {@link
     * PgVectorRepository#delete} now skips any id still referenced by a live
     * {@code catalog_document_chunks} row in this collection — a chunk another
     * document's manifest still points at survives, silently, rather than being
     * destroyed and leaving that document's manifest dangling. Callers remain
     * responsible for removing their OWN document's manifest rows; this only
     * protects chunks OTHER documents still reference. See {@link
     * PgVectorRepository#delete}'s javadoc for the full rationale.
     *
     * <p>Request: {"collection": "...", "ids": ["...", ...]}
     * <p>Response 200: {"deleted": N} — rows ACTUALLY deleted (RLS makes foreign
     * tenants' rows invisible, and a still-referenced id is silently skipped rather
     * than counted, so this can be less than {@code ids.length} even with no
     * cross-tenant ids present)
     */
    private void handleStoreDelete(HttpExchange ex, String method) throws IOException {
        requireMethod(ex, method, "POST");
        var repo   = requirePgRepo(ex);
        var tenant = requireTenant(ex);
        Map<String, Object> body = readBody(ex);
        String collection  = requireString(body, "collection");
        List<String> ids   = requireStringList(body, "ids");

        int deleted = repo.delete(tenant, collection, ids);
        HttpUtil.send(ex, 200, json(Map.of("deleted", deleted)));
    }

    /**
     * POST /v1/vectors/update-metadata  (RDR-152 bead nexus-enehl)
     *
     * <p>Metadata-only update on existing chunks — no re-embedding.
     * Used by the Python {@code _ServiceCollectionStub.update()} call from
     * {@code _run_index_frecency_only}: updates {@code frecency_score} on
     * already-stored chunks without touching document text or vectors.
     *
     * <p>Request:
     * <pre>
     * {
     *   "collection": "code__owner__voyage-code-3__v1",
     *   "ids":        ["sha256hex...", ...],
     *   "metadatas":  [{"frecency_score": 0.75, ...}, ...]
     * }
     * </pre>
     *
     * <p>Response 200: {"updated": N, "missing": [ids...]}. {@code missing} names the
     * ids that had no matching row (nexus-5xn3k.2, memo §3.6, AC6 engine half): a stale
     * {@code existing_ids} probe on the client's {@code _upsert_skip_reembed} path routes
     * an id here believing it already has a stored vector — when that belief is wrong the
     * client must be able to re-route the id through a full upsert instead of silently
     * losing content. Detection lives here; the client-side reroute is a separate bead.
     *
     * <p>{@code delete_keys} (nexus-w94eo, optional): top-level metadata keys to remove
     * from every id in this batch, stripped from the STORED row before this request's
     * {@code metadatas} are merged on top — this endpoint no longer REPLACES metadata
     * wholesale ({@code PgVectorRepository.mergeMetadata}). A merge can only add or
     * overwrite a key, never retract one by omission, so a caller that must clear a
     * stale key (e.g. {@code quality_gate_overridden} once a document's re-index comes
     * back clean) names it here instead of relying on leaving it out of {@code
     * metadatas}. A named key the incoming row also carries lands with the incoming
     * value.
     */
    private void handleUpdateMetadata(HttpExchange ex, String method) throws IOException {
        requireMethod(ex, method, "POST");
        var repo   = requirePgRepo(ex);
        var tenant = requireTenant(ex);
        Map<String, Object> body = readBody(ex);
        String collection                     = requireString(body, "collection");
        List<String> ids                      = requireStringList(body, "ids");
        List<Map<String, Object>> metadatas   = optMetadataList(body, "metadatas", ids.size());
        List<String> deleteKeys               = optStringList(body, "delete_keys");

        if (metadatas.size() != ids.size()) {
            throw new IllegalArgumentException(
                    "metadatas length " + metadatas.size() + " != ids length " + ids.size());
        }

        if (observeChunkKeys(ex, tenant, collection, "update-metadata", metadatas, ids.size())) return;
        // RDR-181 (bead nexus-f0r8p.2): updateMetadata now returns the actual
        // affected-row count rather than void — report it verbatim instead of
        // assuming every id existed (a stale/deleted id previously reported as
        // "updated" with no row actually touched).
        var outcome = repo.updateMetadataWithMissing(
                tenant, collection, ids, metadatas, deleteKeys == null ? List.of() : deleteKeys);
        HttpUtil.send(ex, 200, json(Map.of("updated", outcome.updated(), "missing", outcome.missing())));
    }

    /**
     * POST /v1/vectors/gc/quarantine-orphans (RDR-191 Phase 1)
     *
     * <p>Server-side anti-join move: every chunk in {@code collection} whose
     * chash has no {@code catalog_document_chunks} row moves to
     * {@code quarantine_collection}. Zero chunk rows / embeddings cross the
     * wire — the response carries only the moved count and a capped sample.
     *
     * <p>Request:
     * <pre>
     * {
     *   "collection": "code__owner__voyage-code-3__v1",
     *   "quarantine_collection": "quarantine-code__owner__voyage-code-3__v1",
     *   "quarantined_at": "2026-08-10T12:00:00Z",
     *   "sample_limit": 20,
     *   "row_limit": 2000            // optional (nexus-a6mon): the BOUNDED sweep
     * }
     * </pre>
     * <p>Response 200 without {@code row_limit} (unbounded, one transaction over
     * every eligible row; the indexer's small incremental prune):
     * {"moved": N, "sample": [{"chash": "...", "title": "..."}, ...]}
     * <p>Response 200 with {@code row_limit} (at most that many rows moved, one
     * commit, statement bound 25 s and gate-lock bound 2 s set by the engine):
     * {"moved": N, "sample": [...], "remaining": R, "row_limit": L} — loop while
     * {@code remaining > 0}; {@code row_limit <= 0} is a 400, never "unbounded".
     *
     * <p>FRACTION FLOOR (nexus-wbfpw.52, vectors-027), optional and additive. A request may carry
     * {@code floor_fraction} (a number in [0, 1]), {@code floor_min_chunks} (default 100, the GC family's
     * minimum; sent without {@code floor_fraction} it is a 400) and {@code force} (boolean, default false).
     * With a {@code floor_fraction} and no {@code force}, the engine judges the reaper's reading INSIDE the
     * move's own call, under the exclusive sweep gate, on the collection's whole reapable set: when that set
     * is at least {@code floor_min_chunks} and strictly more than {@code floor_fraction} of every stored
     * chunk, nothing moves and the response is {@code {"moved": 0, "sample": [], "refused": true,
     * "reapable_count": R, "total_count": T, ...}} (with {@code "remaining": R} and {@code "row_limit"} on
     * the bounded form), plus one {@code gc_quarantine_orphans_refused} gc_audit row (skipped when the newest such row of the collection has identical counts and floor values and is under an hour old). {@code force} skips the
     * judgement. EVERY response, floor or not, carries {@code "floor"}: {@code {"given": false}} when the
     * request had no floor, else {@code {"given": true, "fraction": f, "min_chunks": n, "force": b}}. An
     * older engine ignores the fields and its response has no {@code floor} key, which is how a client
     * detects that it was never guarded. A request without a floor takes the unchanged path.
     *
     * <p>CLIENT RETENTION STAMP (nexus-alsq3, vectors-056), optional and additive. A request may carry
     * {@code quarantine_expires_at}, an absolute instant {@code yyyy-MM-ddTHH:mm:ssZ} (the shape of
     * {@code quarantined_at}); anything else, or a non-string, is a 400. The engine writes it as the metadata key
     * {@code quarantine_expires_at} on the rows that call moved, and its expiry of client-moved knowledge quarantine
     * then waits for the later of its own retention and that instant. It rides every form: with a floor it goes to
     * {@code gc_quarantine_orphans_floored} as the floor does; WITHOUT a floor it goes to the same function with no
     * floor (which judges nothing and calls the move untouched), and the response keeps the floor-less shape. An
     * older engine ignores the field and expires at its own retention; it says nothing in its response either way.
     * The engine accepts the field for any origin, but only the knowledge expiry reads the stamp, so the client sends
     * it for a knowledge origin only.
     */
    private void handleGcQuarantineOrphans(HttpExchange ex, String method) throws IOException {
        requireMethod(ex, method, "POST");
        var repo   = requirePgRepo(ex);
        var tenant = requireTenant(ex);
        // RDR-222 Phase 1: an Idempotency-Key the engine cannot use is a 400 and nothing runs, never an ignored
        // key (an ignored key reads `unknown` on the status route, and a polling client would resend into a
        // second execution). The shape is judged below, once the body says whether it is a keyed form.
        KeyedRequest keyed = keyedRequest(ex);
        byte[] raw = readBodyBytes(ex);
        Map<String, Object> body = parseBody(raw);
        String collection           = requireString(body, "collection");
        String quarantineCollection = requireString(body, "quarantine_collection");
        dev.nexus.service.db.QuarantineOrigin.requireMoverSibling(quarantineCollection);
        String quarantinedAt        = requireString(body, "quarantined_at");
        // nexus-0uuit/sybbh crit-fix critique 2026-08-19 (code-review-expert):
        // sample_limit was caller-supplied with no upper bound, unlike every
        // other gc_audit producer -- clamp server-side to the same forensic
        // UPPER BOUND gc_audit's writers already honor (defense in depth:
        // the SQL side, nexus.gc_quarantine_orphans / catalog-033-2, also
        // enforces this ceiling independently, AND floors a negative value
        // to 0 -- something this clamp alone does not do, see
        // #clampSampleLimit's javadoc).
        int sampleLimit = clampSampleLimit(optInt(body, "sample_limit", 20));

        // nexus-a6mon: an optional `row_limit` selects the BOUNDED sweep. Additive:
        // a request without it is the unbounded form exactly as before, so no
        // released client changes behaviour. With it, one call moves at most
        // row_limit rows in one committed transaction and the response gains
        // `remaining`, which is the caller's loop terminator -- loop while it is
        // positive, and wait on pg_stat_activity (never a clock) between calls,
        // or the still-committing previous call and the next one build a lock
        // convoy (measured on the owner-1.1 repair: three stacked UPDATEs, one
        // working at 81 s, two blocked).
        int rowLimit = resolveRowLimit(body);

        // nexus-wbfpw.52: the optional fraction floor. Absent floor_fraction means NO floor and the unchanged
        // path below; the response still echoes {"given": false} so a client can tell this engine knows the field.
        FloorRequest floor = resolveFloor(body);
        // nexus-alsq3: the client's retention stamp. A malformed one is a 400 and nothing runs.
        final String expiresAt = resolveQuarantineExpiresAt(body);
        if (floor.given() || expiresAt != null) {
            // The stamp is written by the floored function, so a request that carries one goes there with or without a
            // floor. Without a floor the function judges nothing and the response keeps the floor-less shape.
            final boolean withFloor = floor.given();
            if (keyed != null) {
                // The keyed form is the bounded one (222-research-14): no row_limit is not.
                if (rowLimit <= 0) { refuseKey(ex, "idempotency_key_unsupported"); }
                final int limit = rowLimit;
                final int dim = keyedDim(ex, keyed, repo, tenant, collection, QUARANTINE_ROUTE, raw);
                this.<PgVectorRepository.QuarantineFlooredOutcome>runKeyed(ex, keyed, tenant, QUARANTINE_ROUTE, raw,
                    dev.nexus.service.db.PgSession.DEFAULT_GC_QUARANTINE_BOUNDED_STATEMENT_TIMEOUT_MS, true,
                    marker -> repo.quarantineOrphansFloored(tenant, collection, quarantineCollection, quarantinedAt,
                        sampleLimit, limit, floor.fraction(), floor.minChunks(), floor.force(), expiresAt, dim, marker),
                    out -> withFloor ? flooredQuarantineBody(out, limit, floor)
                                     : unflooredQuarantineBody(out, limit, floor));
                return;
            }
            var out = repo.quarantineOrphansFloored(tenant, collection, quarantineCollection, quarantinedAt,
                sampleLimit, rowLimit > 0 ? rowLimit : null, floor.fraction(), floor.minChunks(), floor.force(),
                expiresAt);
            HttpUtil.send(ex, 200, json(withFloor ? flooredQuarantineBody(out, rowLimit, floor)
                                                  : unflooredQuarantineBody(out, rowLimit, floor)));
            return;
        }

        if (rowLimit > 0) {
            if (keyed != null) {
                final int limit = rowLimit;
                final int dim = keyedDim(ex, keyed, repo, tenant, collection, QUARANTINE_ROUTE, raw);
                this.<PgVectorRepository.QuarantineBoundedOutcome>runKeyed(ex, keyed, tenant, QUARANTINE_ROUTE, raw,
                    dev.nexus.service.db.PgSession.DEFAULT_GC_QUARANTINE_BOUNDED_STATEMENT_TIMEOUT_MS, true,
                    marker -> repo.quarantineOrphansBounded(
                        tenant, collection, quarantineCollection, quarantinedAt, sampleLimit, limit, dim, marker),
                    out -> boundedQuarantineBody(out, limit, floor));
                return;
            }
            var bounded = repo.quarantineOrphansBounded(
                tenant, collection, quarantineCollection, quarantinedAt, sampleLimit, rowLimit);
            HttpUtil.send(ex, 200, json(boundedQuarantineBody(bounded, rowLimit, floor)));
            return;
        }

        if (keyed != null) {
            // The unbounded form: no key can be honoured.
            refuseKey(ex, "idempotency_key_unsupported");
        }
        var outcome = repo.quarantineOrphans(tenant, collection, quarantineCollection, quarantinedAt, sampleLimit);
        HttpUtil.send(ex, 200, json(Map.of(
            "moved", outcome.moved(), "sample", outcome.sample(), "floor", floor.echo())));
    }

    static final String QUARANTINE_ROUTE = "/v1/vectors/gc/quarantine-orphans";
    static final String RESTORE_ROUTE = "/v1/vectors/gc/restore-rereferenced";
    static final String EXPIRE_ROUTE = "/v1/vectors/gc/expire-quarantine";
    /** RDR-222 (nexus-k9kr9): the fourth keyed route, {@code /gc/quarantine-restore}. */
    static final String QUARANTINE_RESTORE_ROUTE = "/v1/vectors/gc/quarantine-restore";

    /**
     * The most distinct chashes one bounded expire page takes: {@code gc_audit}'s chash ceiling, equal to the
     * clamp inside {@code nexus.gc_expire_quarantine_bounded} (vectors-035), so the response echoes the
     * {@code row_limit} the function applied. Pinned by {@code VectorHandlerRowLimitRoutingTest} and the
     * function's own clamp test.
     */
    static final int GC_EXPIRE_ROW_LIMIT_MAX = 5_000;

    /**
     * The body of the bounded, floor-less quarantine form. One function for the keyed and the unkeyed call, so
     * a replayed body and a first body come from the same builder and the unkeyed body is unchanged.
     */
    static Map<String, Object> boundedQuarantineBody(PgVectorRepository.QuarantineBoundedOutcome bounded,
                                                     int rowLimit, FloorRequest floor) {
        return Map.of(
            "moved", bounded.moved(),
            "sample", bounded.sample(),
            "remaining", bounded.remaining(),
            "row_limit", rowLimit,
            "floor", floor.echo());
    }

    /**
     * The body of a floor-less call that rode the floored function only to carry the retention stamp (nexus-alsq3):
     * the same keys as the bounded or unbounded floor-less form, so a stamp changes nothing a client reads.
     */
    static Map<String, Object> unflooredQuarantineBody(PgVectorRepository.QuarantineFlooredOutcome out,
                                                       int rowLimit, FloorRequest floor) {
        if (rowLimit > 0) {
            return boundedQuarantineBody(new PgVectorRepository.QuarantineBoundedOutcome(
                out.moved(), out.sample(), out.remaining() == null ? 0L : out.remaining()), rowLimit, floor);
        }
        return Map.of("moved", out.moved(), "sample", out.sample(), "floor", floor.echo());
    }

    /** Fixed-width UTC instant, the shape {@code quarantined_at} has and the engine compares as text. */
    private static final java.util.regex.Pattern QUARANTINE_STAMP =
        java.util.regex.Pattern.compile("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$");

    /**
     * The optional {@code quarantine_expires_at} of {@code gc/quarantine-orphans} (nexus-alsq3): absent or JSON null is
     * none; a present value must be a string of the form {@code yyyy-MM-ddTHH:mm:ssZ}, else a 400, never a stamp
     * silently dropped (a retention that vanishes is the failure this field exists to prevent). Pinned by
     * {@code GcQuarantineExpiresAtRouteTest}.
     */
    static String resolveQuarantineExpiresAt(Map<String, Object> body) {
        Object raw = body.get("quarantine_expires_at");
        if (raw == null) return null;
        if (!(raw instanceof String str) || !QUARANTINE_STAMP.matcher(str).matches()) {
            throw new IllegalArgumentException(
                "quarantine_expires_at must be a string of the form yyyy-MM-ddTHH:mm:ssZ, got: " + raw);
        }
        return str;
    }

    /** The body of the floored quarantine form, bounded when {@code rowLimit > 0}. */
    static Map<String, Object> flooredQuarantineBody(PgVectorRepository.QuarantineFlooredOutcome out,
                                                     int rowLimit, FloorRequest floor) {
        var resp = new java.util.LinkedHashMap<String, Object>();
        resp.put("moved", out.moved());
        resp.put("sample", out.sample());
        if (rowLimit > 0) {
            resp.put("remaining", out.remaining());
            resp.put("row_limit", rowLimit);
        }
        resp.put("refused", out.refused());
        if (out.reapableCount() != null) resp.put("reapable_count", out.reapableCount());
        if (out.totalCount() != null) resp.put("total_count", out.totalCount());
        resp.put("floor", floor.echo());
        return resp;
    }

    /** The body of the bounded restore form. */
    static Map<String, Object> boundedRestoreBody(PgVectorRepository.RestoreBoundedOutcome bounded, int rowLimit) {
        return Map.of(
            "restored", bounded.restored(),
            "remaining", bounded.remaining(),
            "row_limit", rowLimit);
    }

    /**
     * The body of the bounded expire form. {@code refused} is {@code null} when the page did not count it
     * ({@code count_refused} false and no floor scan); the map is insertion-ordered and null-tolerant, so a
     * first body, a replayed body and the stored copy are one shape.
     */
    static Map<String, Object> boundedExpireBody(PgVectorRepository.ExpireBoundedOutcome out, int rowLimit) {
        var body = new java.util.LinkedHashMap<String, Object>();
        body.put("expired", out.expired());
        body.put("refused", out.refused());
        body.put("more", out.more());
        body.put("row_limit", rowLimit);
        body.put("floor_refused", out.floorRefused());
        return body;
    }

    // The keyed forms resolve their collection's dimension BEFORE keyedSweep.run claims a ledger row: an unknown
    // collection then fails exactly as the unkeyed call does (422 unregistered_collection, no row), and a cold
    // CollectionRegistry cache is not a second withTenant inside the 95 s lease the claim sized for one.

    /**
     * The collection's dimension for a keyed form, resolved before the claim. When the collection is not registered
     * the request cannot run; if its key already COMMITTED (the collection was removed since), the stored response
     * is replayed as a claim would have, otherwise the error propagates to the ladder as it does unkeyed.
     */
    private int keyedDim(HttpExchange ex, KeyedRequest keyed, PgVectorRepository repo, String tenant,
                         String collection, String route, byte[] raw) throws IOException {
        try {
            return repo.dimForCollection(tenant, collection);
        } catch (dev.nexus.service.db.UnregisteredCollectionException e) {
            if (keyedSweep.answerCommitted(ex, tenant, keyed.id(), keyed.header(), route, raw)) {
                throw new SkipHandlerException();
            }
            throw e;
        }
    }

    /** A keyed request: its header value as sent and the UUID it parsed to. */
    private record KeyedRequest(String header, java.util.UUID id) {}

    /**
     * The request's {@code Idempotency-Key}, or null when it carries none. A present key that is not a canonical
     * UUID is a 400 {@code idempotency_key_malformed}: no ledger row, no work. A key on an engine built without a
     * ledger is {@code idempotency_key_unsupported}, as on any shape the engine cannot key.
     */
    private KeyedRequest keyedRequest(HttpExchange ex) throws IOException {
        String header = ex.getRequestHeaders().getFirst(KeyedSweep.KEY_HEADER);
        if (header == null) return null;
        java.util.UUID id = KeyedSweep.parseKey(header);
        if (id == null) refuseKey(ex, "idempotency_key_malformed");
        if (keyedSweep == null) refuseKey(ex, "idempotency_key_unsupported");
        return new KeyedRequest(header, id);
    }

    /** Answer 400 {@code code} and stop the handler. */
    private void refuseKey(HttpExchange ex, String code) throws IOException {
        KeyedSweep.refuse(ex, code);
        throw new SkipHandlerException();
    }

    private <O> void runKeyed(HttpExchange ex, KeyedRequest keyed, String tenant, String route, byte[] raw,
                              long attemptBoundMs, boolean quarantineForm,
                              java.util.function.Function<PgVectorRepository.LedgerMarker<O>, O> sweep,
                              java.util.function.Function<O, Map<String, Object>> bodyOf) throws IOException {
        keyedSweep.run(ex, tenant, keyed.id(), keyed.header(), route, raw, attemptBoundMs, quarantineForm,
            sweep, bodyOf);
    }

    /** The default {@code floor_min_chunks} when a request sends only {@code floor_fraction}: the GC family's 100. */
    static final int GC_FLOOR_MIN_CHUNKS_DEFAULT = 100;

    /**
     * The optional floor on {@code gc/quarantine-orphans} (nexus-wbfpw.52). {@code given} is true exactly when the
     * request carried a {@code floor_fraction}; {@code fraction} and {@code minChunks} are null otherwise.
     */
    record FloorRequest(boolean given, Double fraction, Integer minChunks, boolean force) {
        /** What the response says about the floor, always present: how a client learns this engine honours it. */
        Map<String, Object> echo() {
            if (!given) return Map.of("given", false);
            return Map.of("given", true, "fraction", fraction, "min_chunks", minChunks, "force", force);
        }
    }

    /**
     * {@code floor_fraction} / {@code floor_min_chunks} / {@code force} routing for {@code handleGcQuarantineOrphans}.
     * A fraction outside [0, 1], a negative minimum, a non-number, a non-boolean {@code force}, or a minimum sent
     * with no fraction is a 400, never a floor silently dropped (a malformed guard that vanishes is the failure this
     * field exists to prevent). Absent {@code floor_fraction} (or an explicit null) is no floor. Pinned by
     * {@code GcQuarantineOrphansFloorRouteTest}.
     */
    static FloorRequest resolveFloor(Map<String, Object> body) {
        Object forceRaw = body.get("force");
        if (forceRaw != null && !(forceRaw instanceof Boolean)) {
            throw new IllegalArgumentException("force must be a boolean, got: " + forceRaw);
        }
        boolean force = Boolean.TRUE.equals(forceRaw);
        Object fractionRaw = body.get("floor_fraction");
        Object minRaw = body.get("floor_min_chunks");
        if (fractionRaw == null) {
            if (minRaw != null) {
                throw new IllegalArgumentException("floor_min_chunks needs floor_fraction (send both, or neither)");
            }
            return new FloorRequest(false, null, null, force);
        }
        if (!(fractionRaw instanceof Number fn) || Double.isNaN(fn.doubleValue())) {
            throw new IllegalArgumentException("floor_fraction must be a number in [0, 1], got: " + fractionRaw);
        }
        double fraction = fn.doubleValue();
        if (fraction < 0.0 || fraction > 1.0) {
            throw new IllegalArgumentException("floor_fraction must be in [0, 1], got: " + fraction);
        }
        int minChunks = GC_FLOOR_MIN_CHUNKS_DEFAULT;
        if (minRaw != null) {
            if (!(minRaw instanceof Number mn) || mn.doubleValue() != Math.rint(mn.doubleValue())) {
                throw new IllegalArgumentException("floor_min_chunks must be an integer >= 0, got: " + minRaw);
            }
            // intValue() wraps a Long past the int range (4294967396 would become 100): a 400, never a wrapped floor.
            if (mn.doubleValue() > Integer.MAX_VALUE) {
                throw new IllegalArgumentException("floor_min_chunks must be <= " + Integer.MAX_VALUE + ", got: " + minRaw);
            }
            if (mn.doubleValue() < 0) {
                throw new IllegalArgumentException("floor_min_chunks must be >= 0, got: " + minRaw);
            }
            minChunks = mn.intValue();
            if (minChunks < 0) {
                throw new IllegalArgumentException("floor_min_chunks must be >= 0, got: " + minChunks);
            }
        }
        return new FloorRequest(true, fraction, minChunks, force);
    }

    /**
     * {@code row_limit} routing for {@code handleGcQuarantineOrphans} (nexus-a6mon,
     * code-review finding on a990fe8f1): ABSENT means the unbounded sweep (0);
     * PRESENT must be an integral number from 1 to {@code Integer.MAX_VALUE}, and a
     * present zero or negative value is a 400, never silently the unbounded transaction
     * the bound exists to prevent; so is a fractional value or one past the int range
     * (RDR-222 A1 review fold-in, nexus-1579m: they had been truncated and wrapped).
     * The first cut folded "present but non-positive" into "absent",
     * so the SQL function's own refusal was unreachable through the route.
     * Pinned by {@code VectorHandlerRowLimitRoutingTest}.
     */
    static int resolveRowLimit(Map<String, Object> body) {
        if (!body.containsKey("row_limit")) {
            return 0;
        }
        Object raw = body.get("row_limit");
        if (!(raw instanceof Number n)) {
            throw new IllegalArgumentException(
                "row_limit must be a positive integer, got: " + raw);
        }
        // The bound is a safety bound, so a malformed one is a 400, never a different one: intValue() truncated
        // 1.5 to 1 and wrapped 4294967297 to 1 (the same guard resolveFloor keeps for floor_min_chunks).
        double d = n.doubleValue();
        if (Double.isNaN(d) || d != Math.rint(d)) {
            throw new IllegalArgumentException(
                "row_limit must be a positive integer, got: " + raw);
        }
        if (d < 1) {
            throw new IllegalArgumentException(
                "row_limit must be >= 1 when present (omit it for the unbounded sweep), got: " + raw);
        }
        if (d > Integer.MAX_VALUE) {
            throw new IllegalArgumentException(
                "row_limit must be <= " + Integer.MAX_VALUE + ", got: " + raw);
        }
        return n.intValue();
    }

    /**
     * Upper-bound clamp for {@code handleGcQuarantineOrphans}'s caller-supplied
     * {@code sample_limit} (nexus-0uuit/sybbh crit-fix critique 2026-08-19, round 2:
     * code-review-expert found the inline {@code Math.min} had zero direct coverage —
     * the one existing test, {@code CatalogGcAuditProducersTest
     * #quarantineOrphans_oversizedSampleLimitRequest_clampsAndFlagsTruncation}, calls
     * {@link PgVectorRepository#quarantineOrphans} directly and only exercises the
     * SQL-side clamp, redundantly re-capping at the identical ceiling — a revert of
     * THIS method would go undetected by any prior test). Extracted to a
     * package-private static method so it is directly unit-testable without an HTTP
     * round trip or a database: see {@code VectorHandlerSampleLimitClampTest}.
     *
     * <p>UPPER-BOUND ONLY, by design, not full parity with the SQL clamp: unlike
     * {@code nexus.gc_quarantine_orphans}'s own {@code LEAST(GREATEST(...,0),5000)}
     * (catalog-033-2), this does not floor a negative {@code requested} value to 0 —
     * {@code Math.min(-1, GC_AUDIT_MAX_CHASHES)} returns {@code -1} unchanged. That is
     * safe end-to-end ONLY because the SQL function's own independent floor is what
     * actually neutralizes a negative value before it reaches {@code LIMIT}; a future
     * caller of this method for some OTHER purpose must not assume it floors.
     */
    static int clampSampleLimit(int requested) {
        return Math.min(requested, dev.nexus.service.db.CatalogRepository.GC_AUDIT_MAX_CHASHES);
    }

    /**
     * POST /v1/vectors/gc/restore-rereferenced (RDR-191 Phase 1)
     *
     * <p>Request:
     * <pre>
     * {
     *   "quarantine_collection": "...",
     *   "origin_collection": "...",
     *   "row_limit": 2000            // optional (nexus-e8h5x): the BOUNDED restore
     * }
     * </pre>
     * <p>Response 200 without {@code row_limit} (unbounded, one transaction over
     * every re-referenced row; the indexer's small incremental restore):
     * {"restored": N}
     * <p>Response 200 with {@code row_limit} (at most that many rows restored, one
     * commit, statement bound 25 s and gate-lock bound 2 s set by the engine):
     * {"restored": N, "remaining": R, "row_limit": L} — loop while
     * {@code remaining > 0}; {@code row_limit <= 0} is a 400, never "unbounded".
     *
     * <p>nexus-wbfpw.64 ([additive]): an optional {@code resolve_siblings: true}, on either form, also asks the engine
     * which quarantine collections may hold chunks of {@code origin_collection} (the reaper's own name for it plus
     * every quarantine collection holding a chunk tagged with it; {@link PgVectorRepository#resolveQuarantineSiblings}),
     * read under a 2 s statement bound of its own. The response then adds {@code "quarantine_collections": [...]}, or
     * {@code "sibling_resolution": "timed_out"} with no list when the bound tripped. The page still runs for the named
     * {@code quarantine_collection} alone (a keyed page is one transaction with its ledger row, so it cannot span
     * siblings); the client sends the route again for each other sibling named. An engine without the field answers
     * neither key, which is how a client tells it apart from this one.
     */
    private void handleGcRestoreRereferenced(HttpExchange ex, String method) throws IOException {
        requireMethod(ex, method, "POST");
        var repo   = requirePgRepo(ex);
        var tenant = requireTenant(ex);
        KeyedRequest keyed = keyedRequest(ex);   // RDR-222 Phase 1, as handleGcQuarantineOrphans
        byte[] raw = readBodyBytes(ex);
        Map<String, Object> body = parseBody(raw);
        coverage.noteBody(ex, body);
        String quarantineCollection = requireString(body, "quarantine_collection");
        String originCollection     = requireString(body, "origin_collection");

        // nexus-e8h5x: an optional `row_limit` selects the BOUNDED restore,
        // mirroring handleGcQuarantineOrphans's identical routing (nexus-a6mon).
        // Additive: a request without it is the unbounded form exactly as
        // before, so no released client changes behaviour.
        boolean resolveSiblings = optBool(body, "resolve_siblings", false);   // nexus-wbfpw.64
        int rowLimit = resolveRowLimit(body);
        if (rowLimit > 0) {
            if (keyed != null) {
                // Restore never takes the RDR-191 sweep gate, so it has no sweep_gate_busy path.
                final int limit = rowLimit;
                final int dim = keyedDim(ex, keyed, repo, tenant, originCollection, RESTORE_ROUTE, raw);
                if (replayAnswered(ex, keyed, tenant, RESTORE_ROUTE, raw, resolveSiblings)) return;
                final Map<String, Object> siblings = siblingFields(repo, tenant, originCollection, resolveSiblings);
                this.<PgVectorRepository.RestoreBoundedOutcome>runKeyed(ex, keyed, tenant, RESTORE_ROUTE, raw,
                    dev.nexus.service.db.PgSession.DEFAULT_GC_RESTORE_BOUNDED_STATEMENT_TIMEOUT_MS, false,
                    marker -> repo.restoreRereferencedBounded(
                        tenant, quarantineCollection, originCollection, limit, dim, marker),
                    out -> withSiblings(boundedRestoreBody(out, limit), siblings));
                return;
            }
            // Read BEFORE the page, so a read that fails outright (a lost connection, not a bound) is a 5xx with
            // nothing committed, never a 5xx hiding a page that already was.
            final Map<String, Object> siblings = siblingFields(repo, tenant, originCollection, resolveSiblings);
            var bounded = repo.restoreRereferencedBounded(tenant, quarantineCollection, originCollection, rowLimit);
            HttpUtil.send(ex, 200, json(withSiblings(boundedRestoreBody(bounded, rowLimit), siblings)));
            return;
        }
        if (keyed != null) {
            refuseKey(ex, "idempotency_key_unsupported");
        }

        final Map<String, Object> siblings = siblingFields(repo, tenant, originCollection, resolveSiblings);
        long restored = repo.restoreRereferenced(tenant, quarantineCollection, originCollection);
        var unbounded = new java.util.LinkedHashMap<String, Object>();
        unbounded.put("restored", restored);
        HttpUtil.send(ex, 200, json(withSiblings(unbounded, siblings)));
    }

    /**
     * POST /v1/vectors/gc/expire-quarantine (RDR-191 Phase 1)
     *
     * <p>Request:
     * <pre>
     * {
     *   "quarantine_collection": "...",
     *   "origin_collection": "...",
     *   "cutoff": "2026-07-27T12:00:00Z",
     *   "floor_fraction": 0.5,
     *   "floor_min_chunks": 50,
     *   "force": false
     * }
     * </pre>
     * <p>Response 200: {"expired": N, "refused": M} — the nexus-mr89x safety
     * floor (see catalog-023 changelog): {@code refused &gt; 0} means the
     * floor fired and nothing was deleted this call.
     *
     * <p>RDR-222 Amendment A1 (nexus-1579m): an optional {@code row_limit} (a positive integer; 400
     * otherwise) selects the BOUNDED form, one page of at most that many chashes (clamped to 5,000), with an
     * optional {@code count_refused} (default true). Its response is {"expired": N, "refused": M|null,
     * "more": bool, "row_limit": L, "floor_refused": bool}, and it accepts an {@code Idempotency-Key}; a key
     * on the unbounded form is 400 {@code idempotency_key_unsupported}.
     *
     * <p>Since vectors-026 this route expires only the rows a CLIENT moved: chunks the engine
     * reaper tagged ({@code quarantined_by = engine-reaper}) are skipped, with or without
     * {@code force}, and the floor counts only the untagged rows. The engine expires its own
     * rows (RDR-192, nexus-2x9xa).
     *
     * <p>nexus-wbfpw.64 ([additive]): an optional {@code resolve_siblings: true}, on either form, adds
     * {@code "quarantine_collections"} (or {@code "sibling_resolution": "timed_out"}) to the response, exactly as on
     * {@code restore-rereferenced}; the page itself still expires only the named {@code quarantine_collection}.
     */
    private void handleGcExpireQuarantine(HttpExchange ex, String method) throws IOException {
        requireMethod(ex, method, "POST");
        var repo   = requirePgRepo(ex);
        var tenant = requireTenant(ex);
        KeyedRequest keyed = keyedRequest(ex);   // RDR-222 Amendment A1, as handleGcRestoreRereferenced
        byte[] raw = readBodyBytes(ex);
        Map<String, Object> body = parseBody(raw);
        String quarantineCollection = requireString(body, "quarantine_collection");
        String originCollection     = requireString(body, "origin_collection");
        String cutoff                = requireString(body, "cutoff");
        double floorFraction        = optDouble(body, "floor_fraction", 0.5);
        int floorMinChunks          = optInt(body, "floor_min_chunks", 50);
        boolean force                = optBool(body, "force", false);
        boolean resolveSiblings      = optBool(body, "resolve_siblings", false);   // nexus-wbfpw.64

        // An optional `row_limit` selects the BOUNDED expire, as on restore-rereferenced: absent is the
        // unbounded form exactly as before, present must be a positive integer.
        int rowLimit = resolveRowLimit(body);
        if (rowLimit > 0) {
            final int limit = Math.min(rowLimit, GC_EXPIRE_ROW_LIMIT_MAX);
            final boolean countRefused = optBool(body, "count_refused", true);
            if (keyed != null) {
                final int dim = keyedDim(ex, keyed, repo, tenant, originCollection, EXPIRE_ROUTE, raw);
                if (replayAnswered(ex, keyed, tenant, EXPIRE_ROUTE, raw, resolveSiblings)) return;
                final Map<String, Object> siblings = siblingFields(repo, tenant, originCollection, resolveSiblings);
                this.<PgVectorRepository.ExpireBoundedOutcome>runKeyed(ex, keyed, tenant, EXPIRE_ROUTE, raw,
                    dev.nexus.service.db.PgSession.DEFAULT_GC_EXPIRE_BOUNDED_STATEMENT_TIMEOUT_MS, true,
                    marker -> repo.expireQuarantineBounded(tenant, quarantineCollection, originCollection,
                        cutoff, floorFraction, floorMinChunks, force, limit, countRefused, dim, marker),
                    out -> withSiblings(boundedExpireBody(out, limit), siblings));
                return;
            }
            final Map<String, Object> siblings = siblingFields(repo, tenant, originCollection, resolveSiblings);
            var bounded = repo.expireQuarantineBounded(tenant, quarantineCollection, originCollection,
                cutoff, floorFraction, floorMinChunks, force, limit, countRefused);
            HttpUtil.send(ex, 200, json(withSiblings(boundedExpireBody(bounded, limit), siblings)));
            return;
        }
        if (keyed != null) {
            refuseKey(ex, "idempotency_key_unsupported");
        }

        final Map<String, Object> siblings = siblingFields(repo, tenant, originCollection, resolveSiblings);
        var outcome = repo.expireQuarantine(tenant, quarantineCollection, originCollection,
                cutoff, floorFraction, floorMinChunks, force);
        var unbounded = new java.util.LinkedHashMap<String, Object>();
        unbounded.put("expired", outcome.expired());
        unbounded.put("refused", outcome.refused());
        HttpUtil.send(ex, 200, json(withSiblings(unbounded, siblings)));
    }

    /**
     * nexus-wbfpw.64: the sibling fields of a {@code resolve_siblings} request, empty when the request did not ask
     * (so a client that does not send the field sees the body it always saw). Asked: {@code quarantine_collections},
     * the quarantine siblings that may hold chunks of the origin, in {@link PgVectorRepository#resolveQuarantineSiblings}'s
     * order, or, when the read ran into its statement bound, {@code sibling_resolution: "timed_out"} and no list. A
     * client reads the PRESENCE of {@code quarantine_collections} as "this engine resolves siblings"; an engine that
     * predates the field answers neither key.
     */
    private static Map<String, Object> siblingFields(PgVectorRepository repo, String tenant, String origin,
                                                     boolean asked) {
        if (!asked) return Map.of();
        var resolved = repo.resolveQuarantineSiblingsBounded(tenant, origin);
        return resolved.timedOut()
            ? Map.of("sibling_resolution", "timed_out")
            : Map.of("quarantine_collections", resolved.names());
    }

    /**
     * nexus-wbfpw.64 (review): a keyed request that already COMMITTED is answered from the ledger, so the sibling read
     * that a fresh page needs before it claims its row would be thrown away; this answers the replay first and returns
     * true, having written the response, so the read is skipped. It asks only when the request asked for siblings (the
     * one case it saves anything), and only a committed row answers: an in-flight or failed one still reads, then claims,
     * as before. The answer is the one {@link KeyedSweep#run} gives a committed key (the stored body, or 422 for a key
     * reused with another body).
     */
    private boolean replayAnswered(HttpExchange ex, KeyedRequest keyed, String tenant, String route, byte[] raw,
                                   boolean resolveSiblings) throws IOException {
        return resolveSiblings && keyedSweep.answerCommitted(ex, tenant, keyed.id(), keyed.header(), route, raw);
    }

    /** {@code body} with {@code siblings} appended, in a map that keeps the key order and tolerates null values. */
    private static Map<String, Object> withSiblings(Map<String, Object> body, Map<String, Object> siblings) {
        if (siblings.isEmpty()) return body;
        var merged = new java.util.LinkedHashMap<String, Object>(body);
        merged.putAll(siblings);
        return merged;
    }

    /**
     * Most chashes one {@code /v1/vectors/gc/quarantine-restore} call takes, from any source. The repository's own
     * ceiling is {@link PgVectorRepository#MAX_QUARANTINE_RESTORE_CHASHES} (5000, gc_audit's chash ceiling); one
     * HTTP call stays well inside the edge's ~30 s deadline at 1000 rows with three vector columns each, and the
     * client pages with {@code next_after} / {@code source.next_offset}.
     */
    static final int MAX_QUARANTINE_RESTORE_PER_CALL = 1000;

    /**
     * Most chashes (or page rows, for the two cursor sources) one KEYED {@code /gc/quarantine-restore} call takes
     * (RDR-222, bead nexus-k9kr9). A keyed call's 200 body is stored in the request ledger, whose cap is
     * {@link KeyedSweep#STORED_RESPONSE_CAP_BYTES} (64 KB) measured as Postgres renders the jsonb; the body is one
     * 13-field row per chash, and the cap's only cut ({@code KeyedSweep#storedResponse}) trims a {@code sample} that
     * this body does not have. So the call is bounded instead, and a replay (or the status route) equals the
     * first response field for field. (Not byte for byte: the first response is Jackson's compact text and the stored
     * copy is rendered back by Postgres from jsonb, which orders keys by length and spaces them; the JSON is the same.)
     * The bound is measured for the worst row and a reserved envelope, and nothing upstream bounds the envelope's
     * sibling count or name length, so {@link #keyedQuarantineRestoreBody} checks the real body against the cap inside
     * the keyed transaction and refuses an over-cap one ({@link #KEYED_RESTORE_BODY_OVER_CAP}, nothing moves).
     *
     * <p>MEASURED, not guessed ({@code KeyedRestoreBodySizeTest} recomputes it from the real body builder and fails if
     * this number is not the largest that fits): one worst-case row is {@value #KEYED_RESTORE_WORST_ROW_BYTES} bytes as
     * Postgres renders it, and the worst-case rest of the body (envelope) is reserved at
     * {@value #KEYED_RESTORE_ENVELOPE_RESERVE_BYTES} bytes, so {@code floor((65536 - 8192) / worst row)} rows fit. The
     * worst row has every field at its longest: a 64-hex chash, the longest outcome, reattach verdict and reason words,
     * a 27-character UTC instant, a 64-character owner tumbler, three 10-digit integers, and the two titles at
     * {@value #KEYED_RESTORE_TITLE_MAX_JSON_BYTES} JSON bytes each. The titles are the one field with no length bound
     * anywhere upstream (a document title and a chunk title are free text), so a keyed body clips them to that many
     * JSON bytes (see {@link #clipJsonBytes}); the unkeyed body is untouched. The envelope reserve covers an origin
     * name and up to 16 quarantine siblings of up to 128 characters, 16 audit ids and the audit source object.
     */
    public static final int MAX_KEYED_QUARANTINE_RESTORE_CHASHES = 74;

    /** A keyed restore row's {@code owner_title} and {@code chunk_title} are cut to this many JSON bytes (escapes counted). */
    public static final int KEYED_RESTORE_TITLE_MAX_JSON_BYTES = 160;

    /** The worst-case rendered size of one keyed row, as measured by {@code KeyedRestoreBodySizeTest}. */
    static final int KEYED_RESTORE_WORST_ROW_BYTES = 773;

    /** What the non-row part of a keyed body is allowed to take; {@code KeyedRestoreBodySizeTest} checks a worst-case envelope fits. */
    static final int KEYED_RESTORE_ENVELOPE_RESERVE_BYTES = 8_192;

    /** The 400 {@code error} of a keyed call that names more chashes than {@link #MAX_KEYED_QUARANTINE_RESTORE_CHASHES}. */
    static final String KEYED_RESTORE_TOO_MANY_CHASHES = "too_many_chashes_for_keyed_restore";

    /**
     * The 422 {@code error} of a keyed call whose 200 body, measured as the ledger measures it, would be over
     * {@link KeyedSweep#STORED_RESPONSE_CAP_BYTES}. The call is rolled back whole (nothing moved) and the key reads
     * {@code rolled_back}; the same request would build the same body, so a resend cannot help: restore fewer
     * chashes, or an origin with fewer or shorter-named quarantine siblings.
     */
    static final String KEYED_RESTORE_BODY_OVER_CAP = "keyed_restore_body_over_cap";

    /** Thrown inside the keyed restore transaction when the body to store is over the ledger's cap. */
    static final class KeyedRestoreBodyOverCapException extends RuntimeException {
        private final int bodyBytes;
        private final int capBytes;

        KeyedRestoreBodyOverCapException(int bodyBytes, int capBytes) {
            super(KEYED_RESTORE_BODY_OVER_CAP + ": the response is " + bodyBytes + " bytes as the request ledger renders it, "
                + "over its " + capBytes + "-byte stored-response cap; nothing was restored. Send fewer chashes, or "
                + "restore this origin without a key (the unkeyed form has no stored copy)");
            this.bodyBytes = bodyBytes;
            this.capBytes = capBytes;
        }

        int bodyBytes() { return bodyBytes; }
        int capBytes() { return capBytes; }
    }

    /**
     * POST /v1/vectors/gc/quarantine-restore (RDR-192 Step 9 Day-2, bead nexus-2x9xa; serves
     * {@code nx t3 quarantine restore})
     *
     * <p>Moves chunks from the origin's quarantine sibling(s) back to
     * {@code origin_collection}, finding the sibling itself (nexus-wbfpw.55: the reaper's own name for the origin and
     * every quarantine collection holding chunks tagged {@code origin_collection} = the origin; see
     * {@link PgVectorRepository#resolveQuarantineSiblings}), with no manifest row required, in one statement under the exclusive sweep gate
     * ({@code nexus.quarantine_restore_chunks}, vectors-025). A chash the origin already has is skipped, never
     * overwritten; the restored row takes a fresh {@code last_written_at}, so the reaper does not take it at its
     * next pass; one {@code quarantine_restore} gc_audit row records the full list of restored chashes.
     * Tenant-scoped under RLS.
     *
     * <p>Request: {@code origin_collection} (a {@code quarantine_collection} is accepted and ignored: clients before
     * nexus-wbfpw.55 derived one from the catalog row, which disagrees with the reaper's for a row that disagrees with
     * its name), and EXACTLY ONE source:
     * <pre>
     * { "chashes": ["64-hex", ...] }                                 // 1 to 1000 named chashes
     * { "audit_id": 123, "offset": 0, "limit": 1000 }                // the chash list of a gc_audit row
     * { "quarantined_since": "2026-09-01T00:00:00Z",                 // chunks quarantined from the origin in a
     *   "quarantined_before": "2026-09-08T00:00:00Z",                // window; one bound or both
     *   "after_chash": "64-hex", "limit": 1000 }
     * </pre>
     * plus optional {@code dry_run} (classify only: no gate, no move, no audit row), {@code reattach} (default
     * {@code true}) and {@code actor} (recorded on the audit row; default {@code operator}). With {@code reattach}, a
     * chunk whose metadata names a document that is still live in the origin also gets that document's manifest row
     * at its position, so it is visible to search and get again (a position the document's manifest already holds
     * another chunk at reports {@code superseded} and writes nothing; see {@code vectors-025}). An {@code audit_id}
     * row must be this tenant's, name the origin, be an operation that quarantined chunks and list every chash it
     * moved (the sibling it records, when it records one, is the one restored from): a {@code gc_quarantine_orphans} row lists only
     * a sample and is refused with 400, the way back for those is the {@code quarantined_since} window.
     *
     * <p>Response 200: {@code {"origin_collection", "quarantine_collection" (the first sibling found, null when none),
     * "quarantine_collections" (every sibling found), "dry_run", "audit_id": N|null, "audit_ids" (one per sibling that
     * wrote an audit row),
     * "restored": n, "would_restore": n, "present": n, "dim_conflict": n, "kept": n, "missing": n, "reattach": bool,
     * "attached": n, "superseded": n, "no_live_owner": n, "no_position": n, "rows": [{"chash", "outcome",
     * "no_manifest": bool|null, "reapable_after": ISO-8601|null, "reattach": str|null, "attached": bool,
     * "owner": tumbler|null, "owner_title": str|null, "position": int|null, "chunk_title": str|null,
     * "reason": str|null, "owner_rows": int|null, "owner_chunks": int|null}, ...],
     * "source": {...}|null, "next_after": "64-hex"|null}}. {@code rows} has one entry per distinct requested chash,
     * in request order. {@code outcome} is {@code restored}, {@code would_restore} (dry run), {@code present} (the
     * origin has it), {@code dim_conflict} (as present, with a different embedding width in the quarantine copy),
     * {@code kept} (refused as a {@code rival}, or because its owner is mid index run or failed its last run
     * ({@code reason} {@code rival}, {@code indexing} or {@code failed}): the chunk stays in quarantine with its keys,
     * whatever {@code reattach} says) or {@code missing}. For a {@code restored} row {@code no_manifest} says the chunk has no own-collection manifest
     * row after the call and {@code reapable_after} is when the reaper may take it again unless an owner row is
     * repaired first; such a chunk is hidden from search and get until it has one. {@code row.reattach} is what the
     * reattach step judged ({@code attach}, {@code superseded}, {@code no_live_owner}, {@code no_position},
     * {@code owned}, or null) whether or not it ran, and {@code attached} says this call wrote the manifest row.
     * {@code reason} says why {@code superseded} was reached ({@code indexing}, {@code complete}, {@code failed}, {@code version},
     * {@code position_taken}, {@code rival}, {@code other_collection}, {@code has_rows}, {@code past_end}, {@code race}),
     * or, on an {@code attach} verdict of a call with {@code reattach} false (or its dry run), {@code owner_link_dropped}
     * for a chunk whose owner its quarantine copy named by {@code catalog_doc_id}/{@code doc_id}: the restored row
     * keeps only the chunk keys, so {@code owner} and {@code position} are not kept and a later call cannot attach it
     * (nexus-l003p),
     * and {@code owner_rows} / {@code owner_chunks} are the owner's manifest rows in the origin after the call
     * against its registered chunk count (a partial attach reads M of N).
     * Page by sending {@code next_after} back as {@code after_chash} (window source) or {@code source.next_offset}
     * back as {@code offset} (audit source) while it is not null.
     *
     * <p>503 {@code {"reason": "quarantine_restore_busy", "retry_after_seconds", "nothing_moved", "audit_ids",
     * "moved_chashes"}} when the collection's sweep gate (or an owning document's index-run lock) is held past the 2 s
     * bound or a statement runs past its bound. Each quarantine sibling is its own transaction, so
     * {@code nothing_moved} is true only when the trip was on the first sibling that moved anything; when it was on a
     * later one, {@code nothing_moved} is false and {@code audit_ids} / {@code moved_chashes} name what the earlier
     * siblings had already committed. Either way the same call may be sent again (a restored chash reads present).
     *
     * <p>KEYED FORM (RDR-222, bead nexus-k9kr9, [additive]): an {@code Idempotency-Key} header makes the call a keyed
     * request on {@code nexus.request_ledger}, as on the three bounded sweeps. Every sibling then runs inside ONE
     * transaction that also commits the ledger marker, under one {@code statement_timeout} budget of 25 s measured from
     * the start of the call (before each sibling the engine sets it to what is left; {@code lock_timeout} stays 2 s), so
     * the effect and the stored response commit together and a replay or {@code GET /v1/requests/<id>} returns the first
     * response. A busy trip on ANY sibling, or a spent budget, rolls the whole call back: the 503 body is the one above
     * with {@code nothing_moved} true, empty {@code audit_ids} and {@code moved_chashes}, and the ledger row reads
     * {@code rolled_back} so the same key can be sent again. The keyed form takes at most
     * {@link #MAX_KEYED_QUARANTINE_RESTORE_CHASHES} chashes: more than that in {@code chashes} is 400
     * {@code too_many_chashes_for_keyed_restore} (with {@code max_chashes} and {@code requested}, nothing runs, no ledger
     * row); {@code limit} on the {@code audit_id} and window sources is clamped to the same number (page with
     * {@code source.next_offset} / {@code next_after}); and the two title fields of each row are cut to
     * {@value #KEYED_RESTORE_TITLE_MAX_JSON_BYTES} JSON bytes. A dry run with a key is 400
     * {@code idempotency_key_unsupported}. A call with no key is exactly as before.
     */
    private void handleGcQuarantineRestore(HttpExchange ex, String method) throws IOException {
        requireMethod(ex, method, "POST");
        var repo   = requirePgRepo(ex);
        var tenant = requireTenant(ex);
        // RDR-222 (nexus-k9kr9): an Idempotency-Key makes the call a keyed request (see the javadoc above).
        KeyedRequest keyed = keyedRequest(ex);
        byte[] raw = readBodyBytes(ex);
        Map<String, Object> body = parseBody(raw);
        coverage.noteBody(ex, body);
        String origin     = requireString(body, "origin_collection");
        // nexus-wbfpw.55: a "quarantine_collection" in the body is accepted and IGNORED. The engine finds the
        // sibling itself (origin name + the chunks' origin_collection tag): a client-derived name disagrees with
        // the reaper's for any origin whose catalog row disagrees with its name (catalog-044), and a restore that
        // trusted it read every chash missing or answered 422. Clients before the fix still send one.
        boolean dryRun = optBool(body, "dry_run", false);
        boolean reattach = optBool(body, "reattach", true);
        String actor = java.util.Objects.requireNonNullElse(optString(body, "actor"), "operator");
        // A dry run writes nothing, so there is nothing for a key to protect, and the engine never ignores a key.
        if (keyed != null && dryRun) {
            refuseKey(ex, "idempotency_key_unsupported");
        }

        List<String> chashes = body.get("chashes") == null ? null : requireStringList(body, "chashes");
        Object auditRaw = body.get("audit_id");
        String sinceRaw = optString(body, "quarantined_since");
        String beforeRaw = optString(body, "quarantined_before");
        int sources = (chashes != null ? 1 : 0) + (auditRaw != null ? 1 : 0)
                    + (sinceRaw != null || beforeRaw != null ? 1 : 0);
        if (sources != 1) {
            throw new IllegalArgumentException("name exactly one source: chashes, audit_id, or "
                + "quarantined_since / quarantined_before (got " + sources + ")");
        }
        int limit = Math.max(1, Math.min(optInt(body, "limit", MAX_QUARANTINE_RESTORE_PER_CALL),
                                         MAX_QUARANTINE_RESTORE_PER_CALL));
        if (chashes != null && chashes.size() > MAX_QUARANTINE_RESTORE_PER_CALL) {
            throw new IllegalArgumentException("at most " + MAX_QUARANTINE_RESTORE_PER_CALL
                + " chashes per call, got " + chashes.size());
        }
        long auditId = 0;
        if (auditRaw != null) {
            try {
                auditId = auditRaw instanceof Number n ? n.longValue() : Long.parseLong(auditRaw.toString());
            } catch (NumberFormatException e) {
                throw new IllegalArgumentException("field 'audit_id' must be an integer");
            }
        }

        if (keyed != null) {
            // The keyed form takes at most MAX_KEYED_QUARANTINE_RESTORE_CHASHES chashes so its full 200 body fits
            // the ledger's stored-response cap and a replay is the first response (see that constant). The three
            // sources are bounded the way each already is: a list over the cap is refused (as it is over 1000), and
            // a page size (`limit`, which both cursor sources already clamp) is clamped to the cap, which loses
            // nothing because the response names the cursor (next_offset / next_after) for the rest.
            if (chashes != null && chashes.size() > MAX_KEYED_QUARANTINE_RESTORE_CHASHES) {
                HttpUtil.send(ex, 400, json(Map.of(
                    "error", KEYED_RESTORE_TOO_MANY_CHASHES,
                    "max_chashes", MAX_KEYED_QUARANTINE_RESTORE_CHASHES,
                    "requested", chashes.size())));
                return;
            }
            final int keyedLimit = Math.min(limit, MAX_KEYED_QUARANTINE_RESTORE_CHASHES);
            final long keyedAuditId = auditId;
            final int offset = Math.max(0, optInt(body, "offset", 0));
            final java.time.Instant since = auditRaw == null && chashes == null ? parseInstant("quarantined_since", sinceRaw) : null;
            final java.time.Instant before = auditRaw == null && chashes == null ? parseInstant("quarantined_before", beforeRaw) : null;
            final String after = auditRaw == null && chashes == null ? parseAfterChash(body.get("after_chash")) : null;
            this.<PgVectorRepository.QuarantineRestoreOutcome>runKeyed(ex, keyed, tenant, QUARANTINE_RESTORE_ROUTE, raw,
                dev.nexus.service.db.PgSession.DEFAULT_GC_RESTORE_BOUNDED_STATEMENT_TIMEOUT_MS, false,
                marker -> {
                    var call = PgVectorRepository.KeyedRestore.begin(marker,
                        dev.nexus.service.db.PgSession.DEFAULT_GC_RESTORE_BOUNDED_STATEMENT_TIMEOUT_MS);
                    if (chashes != null) {
                        return repo.quarantineRestoreKeyed(tenant, origin, chashes, actor, reattach, call);
                    } else if (auditRaw != null) {
                        return repo.quarantineRestoreFromAuditKeyed(tenant, origin, keyedAuditId, offset, keyedLimit,
                                                                    actor, reattach, call);
                    }
                    return repo.quarantineRestoreSelectedKeyed(tenant, origin, since, before, after, keyedLimit, actor,
                                                               reattach, call);
                },
                out -> keyedQuarantineRestoreBody(origin, reattach, out));
            return;
        }

        PgVectorRepository.QuarantineRestoreOutcome result;
        if (chashes != null) {
            result = repo.quarantineRestore(tenant, origin, null, chashes, actor, dryRun, reattach);
        } else if (auditRaw != null) {
            int offset = Math.max(0, optInt(body, "offset", 0));
            result = repo.quarantineRestoreFromAudit(tenant, origin, null, auditId, offset, limit, actor, dryRun,
                                                     reattach);
        } else {
            result = repo.quarantineRestoreSelected(tenant, origin, null,
                parseInstant("quarantined_since", sinceRaw), parseInstant("quarantined_before", beforeRaw),
                parseAfterChash(body.get("after_chash")), limit, actor, dryRun, reattach);
        }
        HttpUtil.send(ex, 200, json(quarantineRestoreBody(origin, dryRun, reattach, result, false)));
    }

    /**
     * The 200 body of {@code /gc/quarantine-restore}. One builder for the unkeyed call and the keyed one (whose body
     * the ledger stores), so a replay is the first response field for field. {@code clipTitles} is the keyed form's
     * title cut ({@link #KEYED_RESTORE_TITLE_MAX_JSON_BYTES}); the unkeyed body is built exactly as it always was.
     */
    static Map<String, Object> quarantineRestoreBody(String origin, boolean dryRun, boolean reattach,
                                                     PgVectorRepository.QuarantineRestoreOutcome result,
                                                     boolean clipTitles) {
        var rows = new ArrayList<Map<String, Object>>(result.rows().size());
        for (var r : result.rows()) {
            var item = new LinkedHashMap<String, Object>();
            item.put("chash", r.chash());
            item.put("outcome", r.outcome());
            item.put("no_manifest", r.noManifest());
            item.put("reapable_after", r.reapableAfter());
            item.put("reattach", r.reattach());
            item.put("attached", r.attached());
            item.put("owner", r.owner());
            item.put("owner_title", clipTitles ? clipJsonBytes(r.ownerTitle(), KEYED_RESTORE_TITLE_MAX_JSON_BYTES)
                                               : r.ownerTitle());
            item.put("position", r.position());
            item.put("chunk_title", clipTitles ? clipJsonBytes(r.chunkTitle(), KEYED_RESTORE_TITLE_MAX_JSON_BYTES)
                                               : r.chunkTitle());
            item.put("reason", r.reason());
            item.put("owner_rows", r.ownerRows());
            item.put("owner_chunks", r.ownerChunks());
            rows.add(item);
        }
        Map<String, Object> source = null;
        if (result.source() != null) {
            source = new LinkedHashMap<>();
            source.put("audit_id", result.source().auditId());
            source.put("operation", result.source().operation());
            source.put("chash_count", result.source().chashCount());
            source.put("chashes_listed", result.source().chashesListed());
            source.put("offset", result.source().offset());
            source.put("next_offset", result.source().nextOffset());
        }
        var out = new LinkedHashMap<String, Object>();
        out.put("origin_collection", origin);
        // The sibling the engine found (the first when several hold chunks of the origin), null when none does.
        out.put("quarantine_collection", result.quarantineCollections().isEmpty()
            ? null : result.quarantineCollections().get(0));
        out.put("quarantine_collections", result.quarantineCollections());
        out.put("dry_run", dryRun);
        out.put("audit_id", result.auditId());
        out.put("audit_ids", result.auditIds());
        out.put("restored", result.restored().size());
        out.put("would_restore", result.wouldRestore().size());
        out.put("present", result.present().size());
        out.put("dim_conflict", result.dimConflict().size());
        out.put("kept", result.kept().size());
        out.put("missing", result.missing().size());
        out.put("reattach", reattach);
        out.put("attached", result.attached().size());
        out.put("superseded", result.reattachVerdict("superseded").size());
        out.put("no_live_owner", result.reattachVerdict("no_live_owner").size());
        out.put("no_position", result.reattachVerdict("no_position").size());
        out.put("rows", rows);
        out.put("source", source);
        out.put("next_after", result.nextAfter());
        return out;
    }

    /**
     * The keyed form's body, the one the ledger stores: {@link #quarantineRestoreBody} with clipped titles, checked
     * against {@link KeyedSweep#STORED_RESPONSE_CAP_BYTES} the way the ledger measures it. It runs in the ledger marker,
     * inside the keyed transaction, so an over-cap body throws {@link KeyedRestoreBodyOverCapException} and the whole
     * call rolls back: a body this route never stores over the cap (the ledger's own cut would add a {@code sample}
     * and {@code sample_truncated} to a body that has no sample, and a replay would differ from the first response).
     */
    static Map<String, Object> keyedQuarantineRestoreBody(String origin, boolean reattach,
                                                          PgVectorRepository.QuarantineRestoreOutcome result) {
        Map<String, Object> body = quarantineRestoreBody(origin, false, reattach, result, true);
        int bytes = KeyedSweep.pgJsonbBytes(body);
        if (bytes > KeyedSweep.STORED_RESPONSE_CAP_BYTES) {
            throw new KeyedRestoreBodyOverCapException(bytes, KeyedSweep.STORED_RESPONSE_CAP_BYTES);
        }
        return body;
    }

    /**
     * {@code s} cut to the longest prefix whose JSON-escaped form is at most {@code maxBytes} UTF-8 bytes (null stays
     * null). Escapes are counted at their worst: a quote or backslash is 2 bytes, any control character 6 (a six-character u-escape),
     * anything else its UTF-8 length; a surrogate pair is never split. The cut is a function of the text alone, so the
     * first response and the stored copy agree.
     */
    static String clipJsonBytes(String s, int maxBytes) {
        if (s == null) return null;
        int bytes = 0;
        int i = 0;
        while (i < s.length()) {
            int cp = s.codePointAt(i);
            int w = cp == '"' || cp == '\\' ? 2
                  : cp < 0x20 ? 6
                  : cp < 0x80 ? 1
                  : cp < 0x800 ? 2
                  : cp < 0x10000 ? 3 : 4;
            if (bytes + w > maxBytes) break;
            bytes += w;
            i += Character.charCount(cp);
        }
        return i == s.length() ? s : s.substring(0, i);
    }

    /** An optional ISO-8601 UTC instant field of {@code /gc/quarantine-restore}: null stays null. */
    static java.time.Instant parseInstant(String field, String raw) {
        if (raw == null) return null;
        try {
            return java.time.Instant.parse(raw);
        } catch (java.time.format.DateTimeParseException e) {
            throw new IllegalArgumentException("field '" + field
                + "' must be an ISO-8601 UTC instant such as 2026-09-01T00:00:00Z, got: " + raw);
        }
    }

    /**
     * Upper bound on the {@code limit} field accepted by {@code
     * /v1/vectors/manifest-less-census} (RDR-192 S2, bead nexus-wbfpw.4) — the
     * AGENTS.md paging convention (N &lt;= 300). Clamped, never rejected with a
     * 400, mirroring {@code TelemetryHandler.MAX_QUERY_RUNS_LIMIT}'s precedent.
     */
    static final int MAX_CENSUS_LIMIT = 300;

    /**
     * POST /v1/vectors/manifest-less-census (RDR-192 Step 2, bead nexus-wbfpw.4)
     *
     * <p>Read-only: classifies every chunk in {@code collection} carrying no
     * OWN-COLLECTION manifest row into exactly one of five buckets (superseded,
     * legacy-unmanifested, dead-owner, no-owner, unclassified) — see {@link
     * PgVectorRepository#MANIFEST_LESS_CENSUS_SQL}'s header comment for the full
     * bucket definitions. First carried by engine-service-v0.1.133; the same
     * text ({@code scripts/sql/manifest_less_census.sql}) runs directly under
     * psql against an older engine.
     *
     * <p>Request:
     * <pre>
     * {
     *   "collection": "knowledge__owner__voyage-context-3__v1",
     *   "limit":      100,     // optional, default 100, clamped to 300
     *   "offset":     0        // optional, default 0
     * }
     * </pre>
     * <p>A {@code collection} starting {@code quarantine-} is refused with 400 —
     * quarantine rows are out of the census by construction (RDR-192 MVV (a)).
     * <p>Response 200: {@code {"collection": "...", "returned": N, "chashes":
     * {bucket: [chash, ...], ...}, "owners": {chash: {"owner_tumbler": str|null,
     * "owner_path": "forward"|"reverse"|null}, ...}, "totals": {bucket: count,
     * ...}, "scope_chunk_total": N}} (round 1 fix, critic + code-review
     * Significant; {@code owners} added in round 4 so a reverse tie-break's
     * winner is visible). {@code owners} carries one entry per chash on THIS
     * page.
     * {@code returned}/{@code chashes} are THIS PAGE only — paged by chash
     * ascending; loop while {@code returned == limit} (offset += limit), exactly
     * like {@code /v1/vectors/store-list}. {@code totals}/{@code
     * scope_chunk_total} are collection-WIDE (computed before LIMIT/OFFSET) and
     * identical on every page, including an empty one — {@code totals} always
     * carries all five bucket keys, and {@code scope_chunk_total} is every chunk
     * this tenant+collection holds in any manifest state, so a wrong tenant or an
     * unknown/typo'd collection reads {@code scope_chunk_total: 0} rather than
     * looking identical to a genuinely clean census.
     */
    private void handleManifestLessCensus(HttpExchange ex, String method) throws IOException {
        requireMethod(ex, method, "POST");
        var repo   = requirePgRepo(ex);
        var tenant = requireTenant(ex);
        Map<String, Object> body = readBody(ex);
        String collection = requireString(body, "collection");
        requireNotQuarantineCollection(repo, tenant, collection);
        int limit  = Math.max(1, Math.min(optInt(body, "limit", 100), MAX_CENSUS_LIMIT));
        int offset = Math.max(0, optInt(body, "offset", 0));

        var result = repo.manifestLessCensus(tenant, collection, limit, offset);
        HttpUtil.send(ex, 200, json(Map.of(
            "collection", collection,
            "returned", result.returned(),
            "chashes", result.chashes(),
            "owners", result.owners(),
            "totals", result.totals(),
            "scope_chunk_total", result.scopeChunkTotal())));
    }

    /**
     * {@code /v1/vectors/manifest-less-census}'s quarantine refusal (RDR-192 S2):
     * a quarantine collection (its catalog row's state, RDR-229 P2.5; a name with no row, its prefix) is out of
     * the census by construction, so the route 400s rather than silently classifying quarantine rows. Package-private
     * so {@code VectorHandlerLifecycleGuardTest} can pin it, and {@code VectorHandlerReapableRouteTest} pins the routes.
     */
    static void requireNotQuarantineCollection(PgVectorRepository repo, String tenant, String collection) {
        dev.nexus.service.db.QuarantineOrigin.requireOutOfCensus(collection, repo.lifecycleState(tenant, collection));
    }

    /**
     * Upper bound on the {@code limit} field accepted by {@code /v1/vectors/reapable}
     * (RDR-192 S8, bead nexus-wbfpw.17): the AGENTS.md paging convention (N &lt;= 300). Clamped,
     * never rejected, like {@link #MAX_CENSUS_LIMIT}.
     */
    static final int MAX_REAPABLE_LIMIT = 300;

    /** Largest {@code grace_seconds} accepted: ten years, far past any real window and well inside interval range. */
    static final long MAX_REAPABLE_GRACE_SECONDS = 315_360_000L;

    /**
     * POST /v1/vectors/reapable (RDR-192 Step 8, bead nexus-wbfpw.17; serves {@code nx t3 gc} and
     * {@code nx store list --reapable})
     *
     * <p>Read-only and tenant-scoped: lists the chunks of {@code collection} that
     * {@code nexus.chunk_is_reapable} (RDR-192 Step 7) selects now, ordered by chash ascending. Any
     * collection prefix (knowledge, docs, code, rdr); a {@code quarantine-} collection is refused with
     * 400. Selection is that predicate and nothing else. With {@code grace_seconds} absent or null the
     * list is what {@code gc_quarantine_orphans} (which passes NULL, the 30 day default) would take at
     * this instant, and what a reaper that passes the same default would take. A {@code grace_seconds}
     * below the default is accepted unclamped (0 to ten years) because this route never deletes, and it
     * lists chunks no destructive consumer takes yet: it is an advisory preview, and a caller must not
     * present it as what a gc pass would do. It is a snapshot: no sweep gate, no lock.
     *
     * <p>Request:
     * <pre>
     * {
     *   "collection":    "docs__owner__voyage-context-3__v1",
     *   "grace_seconds": 86400,   // optional, integer 0 to 315360000; absent or null = engine default (30 days)
     *   "after_chash":   "64-hex", // optional keyset cursor, exclusive; absent or null starts at the beginning
     *   "limit":         100,     // optional, default 100, clamped to 1..300
     *   "offset":        0        // optional, default 0, applied after the cursor
     * }
     * </pre>
     * <p>Response 200: {@code {"collection": "...", "grace_seconds": N|null, "returned": N, "next_after":
     * "64-hex"|null, "chunks": [{"chash": "64-hex", "created_at": ISO-8601, "last_written_at": ISO-8601,
     * "ownerless_since": ISO-8601, "title": str|null, "catalog_doc_id": str|null,
     * "text_prefix": str|null}, ...]}}.
     * {@code ownerless_since} is the instant the grace counts from, {@code GREATEST(last_written_at,
     * orphaned_at)} (the later of the last write and the moment the chunk last lost an owner, read from
     * {@code nexus.chunk_orphaned_at}); it is never earlier than {@code last_written_at}, and a chunk with no
     * orphaning record reports its {@code last_written_at}. Additive and for display only: the predicate alone
     * decides which chunks are listed. {@code grace_seconds} echoes the request,
     * {@code null} meaning the default. {@code title} and {@code catalog_doc_id} name the document
     * the chunk's MANIFEST gives as its owner (its catalog title and tumbler; the own-collection manifest row first,
     * then the lowest tumbler) and are {@code null} when no manifest row names one; {@code text_prefix} is the first
     * 80 characters of the chunk's text. None of them reads the chunk row's metadata, which is last-writer-wins on a
     * shared chunk (RDR-236 Phase 3). All three are {@code null} when a live sensitive document in any collection holds
     * the same text (nexus-rfvyy.9, RDR-243): the owner named can be that document and the prefix is its text.
     * Page by sending {@code next_after} back as {@code after_chash} while it is not null; {@code next_after}
     * is null when fewer than {@code limit} rows came back. Use the cursor, not {@code offset}, for any
     * consumer that acts on a page before fetching the next: acting shrinks the set, and an offset then skips rows.
     * The listing is a lock-free snapshot, so a consumer that deletes must not delete by these ids: it needs a
     * route that re-checks the predicate in its own statement.
     */
    private void handleReapable(HttpExchange ex, String method) throws IOException {
        requireMethod(ex, method, "POST");
        var repo   = requirePgRepo(ex);
        var tenant = requireTenant(ex);
        Map<String, Object> body = readBody(ex);
        String collection = requireString(body, "collection");
        requireNotQuarantineCollection(repo, tenant, collection);
        int limit  = Math.max(1, Math.min(optInt(body, "limit", 100), MAX_REAPABLE_LIMIT));
        int offset = Math.max(0, optInt(body, "offset", 0));
        Long graceSeconds = parseGraceSeconds(body.get("grace_seconds"));
        String afterChash = parseAfterChash(body.get("after_chash"));

        var rows = repo.reapableChunks(tenant, collection, graceSeconds, afterChash, limit, offset);
        var chunks = new ArrayList<Map<String, Object>>(rows.size());
        for (var r : rows) {
            // LinkedHashMap, not Map.of: title and catalog_doc_id are null when no manifest row names an owner.
            var item = new LinkedHashMap<String, Object>();
            item.put("chash", r.chash());
            item.put("created_at", r.createdAt());
            item.put("last_written_at", r.lastWrittenAt());
            item.put("ownerless_since", r.ownerlessSince());
            item.put("title", r.title());
            item.put("catalog_doc_id", r.catalogDocId());
            item.put("text_prefix", r.textPrefix());
            chunks.add(item);
        }
        var out = new LinkedHashMap<String, Object>();
        out.put("collection", collection);
        out.put("grace_seconds", graceSeconds);
        out.put("returned", chunks.size());
        out.put("next_after", chunks.size() >= limit ? chunks.get(chunks.size() - 1).get("chash") : null);
        out.put("chunks", chunks);
        HttpUtil.send(ex, 200, json(out));
    }

    /**
     * {@code after_chash} of {@code /v1/vectors/reapable}: absent, null or empty is no cursor;
     * otherwise a canonical 64-character lowercase hex chash. Package-private for a direct unit pin.
     */
    static String parseAfterChash(Object raw) {
        if (raw == null) return null;
        if (!(raw instanceof String str)) {
            throw new IllegalArgumentException("field 'after_chash' must be a 64-character hex chash");
        }
        if (str.isEmpty()) return null;
        if (!str.matches("[0-9a-f]{64}")) {
            throw new IllegalArgumentException("field 'after_chash' must be a 64-character lowercase hex chash");
        }
        return str;
    }

    /**
     * {@code grace_seconds} of {@code /v1/vectors/reapable}: absent or null is {@code null} (the
     * engine default); otherwise a whole number from 0 to {@link #MAX_REAPABLE_GRACE_SECONDS}.
     * A string, a fraction or a negative number is a 400. Package-private for a direct unit pin.
     */
    static Long parseGraceSeconds(Object raw) {
        if (raw == null) return null;
        long v;
        if (raw instanceof Integer || raw instanceof Long || raw instanceof Short || raw instanceof Byte) {
            v = ((Number) raw).longValue();
        } else {
            throw new IllegalArgumentException("field 'grace_seconds' must be a whole number of seconds");
        }
        if (v < 0 || v > MAX_REAPABLE_GRACE_SECONDS) {
            throw new IllegalArgumentException(
                "field 'grace_seconds' must be between 0 and " + MAX_REAPABLE_GRACE_SECONDS + ", got " + v);
        }
        return v;
    }

    /**
     * GET /v1/vectors/collections
     * Response 200: [{"name":"..."}, ...] — the tenant's collections only (RLS)
     */
    private void handleCollections(HttpExchange ex, String method) throws IOException {
        requireMethod(ex, method, "GET");
        var repo   = requirePgRepo(ex);
        var tenant = requireTenant(ex);
        var cols = repo.listCollections(tenant);
        HttpUtil.send(ex, 200, json(cols));
    }

    /**
     * GET /v1/vectors/stats
     * Response 200: [{"name":"...","dim":384,"count":N,"last_write":"2026-..."}, ...]
     *
     * <p>Per-collection vector statistics from {@code nexus.collection_vector_stats}
     * (RDR-156 P3, Decision 4) — tombstone-filtered live counts, one round-trip for
     * all of the tenant's collections. Replaces doctor/status N+1 count() loops.
     *
     * <p>{@code ?fields=routing} (nexus-mz9jv, additive) answers with the catalog-only routing listing
     * instead: {@code [{"name", "content_type", "owner_id", "embedding_model", "lifecycle_state",
     * "superseded_by"?}, ...]}, the same collections the full route lists (those that hold chunks), with the
     * same {@code lifecycle_state} filter, and no {@code dim}, {@code count}, {@code stored_count} or
     * {@code last_write}. A router reads only catalog columns, so it skips the liveness scan.
     */
    private void handleStats(HttpExchange ex, String method) throws IOException {
        requireMethod(ex, method, "GET");
        var repo   = requirePgRepo(ex);
        var tenant = requireTenant(ex);
        // nexus-bc7ps: absent/blank/"all" lifecycle_state = the full inventory (default);
        // a named state is an exact match on the joined catalog row; anything else is a
        // 400 naming the set rather than a silently empty list.
        String lifecycleFilter;
        try {
            lifecycleFilter = dev.nexus.service.db.CatalogRepository
                .normalizeLifecycleFilter(optionalQueryParam(ex, "lifecycle_state"));
        } catch (IllegalArgumentException e) {
            HttpUtil.send(ex, 400, json(Map.of("error", e.getMessage())));
            return;
        }
        // nexus-mz9jv: ?fields=routing is the catalog-only listing for routing callers (see
        // PgVectorRepository.collectionRouting); absent is the full stats. An engine older than this ignores the
        // parameter and answers with the full rows, which a client tells apart by their count/dim keys.
        String fields = optionalQueryParam(ex, "fields");
        if (fields != null && !fields.isBlank() && !"routing".equals(fields)) {
            HttpUtil.send(ex, 400, json(Map.of("error", "fields must be 'routing' or absent, got '" + fields + "'")));
            return;
        }
        long handlerStartNanos = System.nanoTime();
        var stats = "routing".equals(fields)
            ? repo.collectionRouting(tenant, lifecycleFilter)
            : repo.collectionStats(tenant, lifecycleFilter);
        long repoMs = (System.nanoTime() - handlerStartNanos) / 1_000_000L;
        String statsBody = json(stats);
        HttpUtil.send(ex, 200, statsBody);
        // nexus-mz9jv: where the seconds go. repo_ms is the engine's SQL (the vector_stats line has the statement
        // alone); the rest of handler_ms is serialisation, compression and the write.
        log.info("event=vector_stats_request variant={} rows={} bytes={} repo_ms={} handler_ms={}",
                 "routing".equals(fields) ? "routing" : "full", stats.size(), statsBody.length(), repoMs,
                 (System.nanoTime() - handlerStartNanos) / 1_000_000L);
    }

    /**
     * GET /v1/vectors/count?collection=...
     * Response 200: {"count": N}
     */
    private void handleCount(HttpExchange ex, String method) throws IOException {
        requireMethod(ex, method, "GET");
        var repo   = requirePgRepo(ex);
        var tenant = requireTenant(ex);
        String collection = requireQueryParam(ex, "collection");
        int count = repo.count(tenant, collection);
        HttpUtil.send(ex, 200, json(Map.of("count", count)));
    }

    /**
     * POST /v1/vectors/embed
     *
     * <p>Embed-only endpoint — returns raw vectors WITHOUT storing.
     * Used by the parity gate (bead nexus-gmiaf.21) to compare Java vs Python
     * embedding output directly (cosine == 1.0 exactly).
     *
     * <p>Request — EXACTLY ONE of {@code collection} or {@code model} (RDR-204
     * Phase 2 fix round, nexus-ft04v.16 fix round: the endpoint's own contract
     * is embed-only, no storage, so it has no collection to REGISTER — a
     * caller comparing a specific model's output directly, independent of any
     * collection's registration state, names {@code model} instead):
     * <pre>
     * {
     *   "collection": "knowledge__owner__voyage-context-3__v1",  // registry-resolved routing
     *   "texts":      ["text0", "text1", ...]
     * }
     * </pre>
     * <pre>
     * {
     *   "model": "voyage-code-3",  // direct model-token routing, no collection involved
     *   "texts": ["text0", "text1", ...]
     * }
     * </pre>
     *
     * <p>Response 200:
     * <pre>
     * {
     *   "embeddings": [[f0, f1, ...], [f0, f1, ...], ...]
     * }
     * </pre>
     *
     * <p>Returns 503 if no EmbedderRouter was configured — a pinned invariant
     * ({@code PgVectorServingContractTest} Order 13): absent backend is an explicit
     * refusal, never a fallback. Returns 400 if the request names neither {@code
     * collection} nor {@code model}, or both.
     */
    private void handleEmbed(HttpExchange ex, String method) throws IOException {
        requireMethod(ex, method, "POST");
        if (embedderRouter == null) {
            HttpUtil.send(ex, 503, json(Map.of("error", "embed endpoint not configured")));
            return;
        }
        if (pgRepo == null) {
            HttpUtil.send(ex, 503, json(Map.of("error", "embed endpoint not configured")));
            return;
        }
        Map<String, Object> body = readBody(ex);
        String collection  = optString(body, "collection");
        String model       = optString(body, "model");
        List<String> texts = requireStringList(body, "texts");
        if ((collection == null) == (model == null)) {
            throw new IllegalArgumentException(
                "exactly one of 'collection' or 'model' is required — collection is "
                + "registry-resolved routing, model is direct model-token routing "
                + "with no collection involved");
        }

        EmbedResult embedResult;
        if (collection != null) {
            // Use embedForCollectionWithUsage to get both embeddings and token count in
            // one API call (bead nexus-ehc4q). RDR-204 Phase 2 (bead nexus-ft04v.16):
            // resolveEmbedderStrict now reads collection's catalog_collections row via
            // CollectionRegistry, needing a TenantScope for its cache-miss fallback —
            // pgRepo's own scope (same DataSource, same RLS gateway) since this handler
            // holds no TenantScope of its own.
            String tenant = RequestContext.tenant();
            embedResult = embedderRouter.embedForCollectionWithUsage(
                pgRepo.tenantScope(), tenant, collection, texts);
        } else {
            // Direct model-token routing (RDR-204 Phase 2 fix round, nexus-ft04v.16 fix
            // round): no collection to resolve, no registry lookup, no tenant needed —
            // resolveEmbedderByModel dispatches purely on the requested model token.
            var embedder = embedderRouter.resolveEmbedderByModel(model);
            embedResult = embedder.embedWithUsage(texts);
        }
        // The float32 vectors are promoted to double exactly (same float32 binary as
        // embedDoubleForCollection — both decode the same base64 blob; the only
        // difference was that embedDouble skipped the Java float intermediate, but the
        // source bits are identical). This avoids a double-embed while capturing tokens.
        List<float[]> float32Vecs = embedResult.embeddings();

        // Convert to List<List<Double>> for JSON serialization, promoting float32 → double.
        List<List<Double>> embeddings = new ArrayList<>(float32Vecs.size());
        for (float[] fv : float32Vecs) {
            List<Double> row = new ArrayList<>(fv.length);
            for (float f : fv) row.add((double) f);
            embeddings.add(row);
        }
        // Emit token count before sending (bead nexus-ehc4q).
        emitTokenUsage(ex, embedResult.tokens());
        HttpUtil.send(ex, 200, json(Map.of("embeddings", embeddings)));
    }

    // ── Token-usage header helper (bead nexus-ehc4q) ─────────────────────────

    /**
     * Emit the {@code X-Nexus-Usage-Tokens} response header when the embedding
     * call consumed a non-zero token count (bead nexus-ehc4q).
     *
     * <p>Must be called BEFORE {@link HttpUtil#send} — once headers are written
     * the exchange is committed and further header mutations are silently ignored.
     *
     * <p>Only sets the header when {@code tokens > 0}: a zero value means the
     * embedder did not report usage (test fakes, ONNX default path, non-embedding
     * endpoints).
     *
     * @param ex     the in-flight HTTP exchange
     * @param tokens token count from the embedding call (0 = not available)
     */
    private static void emitTokenUsage(HttpExchange ex, long tokens) {
        if (tokens > 0) {
            ex.getResponseHeaders().set(USAGE_TOKENS_HEADER, Long.toString(tokens));
        }
    }

    /**
     * Emit the {@code X-Nexus-Skipped-Collections} response header when a
     * multi-collection fan-out read dropped one or more unregistered names
     * (RDR-204 Phase 2 fix round 2, nexus-ft04v.16 fix round 2, S1).
     *
     * <p>Must be called BEFORE {@link HttpUtil#send} — once headers are written
     * the exchange is committed and further header mutations are silently ignored.
     *
     * <p>Only sets the header when {@code skipped} is non-empty: an old client
     * that never inspects this header sees a byte-identical response either way
     * (no body-shape change, ever) — see {@link #SKIPPED_COLLECTIONS_HEADER}'s
     * own javadoc for why this is a header and not a body field.
     *
     * @param ex      the in-flight HTTP exchange
     * @param skipped names dropped from the fan-out (never null; empty = nothing
     *                dropped)
     */
    private static void emitSkippedCollections(HttpExchange ex, List<String> skipped) {
        if (!skipped.isEmpty()) {
            ex.getResponseHeaders().set(SKIPPED_COLLECTIONS_HEADER, SkippedCollectionsHeader.encode(skipped));
        }
    }

    // ── Request parsing helpers ───────────────────────────────────────────────

    private Map<String, Object> readBody(HttpExchange ex) throws IOException {
        return parseBody(readBodyBytes(ex));
    }

    /** The request body exactly as received; the keyed sweep forms hash these bytes (RDR-222 Phase 1). */
    private byte[] readBodyBytes(HttpExchange ex) throws IOException {
        try (InputStream is = ex.getRequestBody()) {
            return is.readAllBytes();
        }
    }

    private Map<String, Object> parseBody(byte[] bytes) throws IOException {
        if (bytes.length == 0) return Map.of();
        return MAPPER.readValue(bytes, MAP_TYPE);
    }

    private String requireString(Map<String, Object> body, String key) {
        Object val = body.get(key);
        if (val == null || val.toString().isBlank()) {
            throw new IllegalArgumentException("missing required field: " + key);
        }
        return val.toString();
    }

    private List<String> requireStringList(Map<String, Object> body, String key) {
        Object val = body.get(key);
        if (!(val instanceof List<?> list)) {
            throw new IllegalArgumentException("field '" + key + "' must be an array");
        }
        List<String> result = new ArrayList<>(list.size());
        for (Object item : list) result.add(item == null ? "" : item.toString());
        return result;
    }

    /** Most distinct chashes one {@code chash_allow} may carry (nexus-jypmj, RDR-232). */
    static final int MAX_CHASH_ALLOW = 3000;

    /**
     * Optional {@code chash_allow} (nexus-jypmj, RDR-232): the chunk hashes a search may return, as an array of
     * 64-lowercase-hex strings, at most {@link #MAX_CHASH_ALLOW} distinct after de-duplication. Absent or JSON
     * null is {@code null} (no restriction, the request as it always was); an empty array is a restriction to
     * nothing. Anything else malformed (not an array, an element that is not a canonical chash, more than the
     * limit) fails the whole request with a 400 that names the field, never a silent drop of the restriction.
     * The returned values are the 32-byte storage form, in first-seen order.
     */
    byte[][] optChashAllow(Map<String, Object> body) {
        Object val = body.get("chash_allow");
        if (val == null) return null;
        if (!(val instanceof List<?> list)) {
            throw new IllegalArgumentException("field 'chash_allow' must be an array of chunk hashes");
        }
        java.util.LinkedHashMap<String, byte[]> distinct = new java.util.LinkedHashMap<>();
        for (int i = 0; i < list.size(); i++) {
            Object item = list.get(i);
            if (!(item instanceof String hex)) {
                throw new IllegalArgumentException(
                    "field 'chash_allow[" + i + "]' must be a string of 64 lowercase hex characters");
            }
            if (distinct.containsKey(hex)) continue;
            try {
                distinct.put(hex, dev.nexus.service.db.Chash.fromHex(hex).toBytes());
            } catch (IllegalArgumentException e) {
                throw new IllegalArgumentException("field 'chash_allow[" + i + "]': " + e.getMessage());
            }
            if (distinct.size() > MAX_CHASH_ALLOW) {
                throw new IllegalArgumentException("field 'chash_allow' holds more than " + MAX_CHASH_ALLOW
                    + " distinct chunk hashes; at most " + MAX_CHASH_ALLOW + " are allowed");
            }
        }
        return distinct.values().toArray(new byte[0][]);
    }

    /**
     * {@code chash_allow} is served by {@code /search}, {@code /query}, {@code /hybrid-search} and {@code
     * /search-per-collection} only. The routes that rank through other statements (metadata-, topic-, graph-hop-
     * and aspect-scoped) refuse it by name rather than ignore it: a search that was meant to be confined to a
     * set of chunks and came back unconfined is the failure the field exists to prevent.
     */
    private static void rejectChashAllow(Map<String, Object> body, String route) {
        if (body.get("chash_allow") != null) {
            throw new IllegalArgumentException("field 'chash_allow' is not supported on " + route
                + "; it applies to /search, /query, /hybrid-search and /search-per-collection");
        }
    }

    /**
     * Optional {@code sensitivity} (nexus-rfvyy.7.3, RDR-243): {@code "exclude"} drops every chunk with a live
     * sensitive owner inside the search statement. Absent or JSON null is the search as it always was. Any other
     * value, a different string, a number, a boolean or an array, is a 400 that names the field: a typo must never
     * silently include the rows the caller meant to keep out. Served by every vector search route.
     */
    static boolean optExcludeSensitive(Map<String, Object> body) {
        return dev.nexus.service.vectors.ChunkSensitivity.excludeFlag(body.get("sensitivity"));
    }

    private List<String> optStringList(Map<String, Object> body, String key) {
        Object val = body.get(key);
        if (val == null) return null;
        if (!(val instanceof List<?> list)) return null;
        List<String> result = new ArrayList<>(list.size());
        for (Object item : list) result.add(item == null ? "" : item.toString());
        return result;
    }

    /**
     * Optional {@code embeddings} field: a list of numeric vectors (one per id),
     * for the same-model vector-passthrough path (nexus-hxry2). Returns null when
     * absent (the default server-side-embed path). Malformed shapes fail loud —
     * a claimed passthrough that cannot be parsed must NOT silently fall back to
     * re-embed (that would mask a client bug and re-bill).
     */
    private List<float[]> optEmbeddingsList(Map<String, Object> body, String key) {
        Object val = body.get(key);
        if (val == null) return null;
        if (!(val instanceof List<?> rows)) {
            throw new IllegalArgumentException("field '" + key + "' must be an array of vectors");
        }
        List<float[]> result = new ArrayList<>(rows.size());
        for (Object row : rows) {
            if (!(row instanceof List<?> nums)) {
                throw new IllegalArgumentException("field '" + key + "' must be an array of numeric vectors");
            }
            float[] vec = new float[nums.size()];
            for (int i = 0; i < nums.size(); i++) {
                Object n = nums.get(i);
                if (!(n instanceof Number num)) {
                    throw new IllegalArgumentException("field '" + key + "' contains a non-numeric component");
                }
                vec[i] = num.floatValue();
            }
            result.add(vec);
        }
        return result;
    }

    @SuppressWarnings("unchecked")
    private List<Map<String, Object>> optMetadataList(Map<String, Object> body, String key, int expectedSize) {
        Object val = body.get(key);
        if (val == null) {
            // Return list of empty maps as default
            List<Map<String, Object>> defaults = new ArrayList<>(expectedSize);
            for (int i = 0; i < expectedSize; i++) defaults.add(Map.of());
            return defaults;
        }
        if (!(val instanceof List<?> list)) {
            throw new IllegalArgumentException("field '" + key + "' must be an array");
        }
        List<Map<String, Object>> result = new ArrayList<>(list.size());
        for (Object item : list) {
            if (item instanceof Map<?, ?> m) result.add((Map<String, Object>) m);
            else result.add(Map.of());
        }
        return result;
    }

    @SuppressWarnings("unchecked")
    private Map<String, Object> optMap(Map<String, Object> body, String key) {
        Object val = body.get(key);
        if (val == null) return null;
        if (val instanceof Map<?, ?> m) return (Map<String, Object>) m;
        return null;
    }

    /** Required integer field: absent or null is a 400, never a silent default. */
    private int requireInt(Map<String, Object> body, String key) {
        if (body.get(key) == null) {
            throw new IllegalArgumentException("missing required field: " + key);
        }
        return optInt(body, key, 0);
    }

    /**
     * Optional {@code {collection: number|null}} map (the per-collection distance thresholds).
     * Absent/null is an empty map; a non-object body or a non-numeric value is a 400.
     */
    private Map<String, Double> optThresholds(Map<String, Object> body, String key) {
        Object val = body.get(key);
        if (val == null) return Map.of();
        if (!(val instanceof Map<?, ?> m)) {
            throw new IllegalArgumentException("field '" + key + "' must be an object of collection -> number|null");
        }
        Map<String, Double> out = new LinkedHashMap<>();
        for (Map.Entry<?, ?> e : m.entrySet()) {
            Object v = e.getValue();
            if (v == null) continue;
            if (!(v instanceof Number num)) {
                throw new IllegalArgumentException(
                    "field '" + key + "' value for '" + e.getKey() + "' must be a number or null");
            }
            out.put(String.valueOf(e.getKey()), num.doubleValue());
        }
        return out;
    }

    private int optInt(Map<String, Object> body, String key, int defaultValue) {
        Object val = body.get(key);
        if (val == null) return defaultValue;
        if (val instanceof Number n) {
            // A long (or bigger) must not wrap into a small positive int and pass a range check.
            double d = n.doubleValue();
            if (Double.isNaN(d) || d < Integer.MIN_VALUE || d > Integer.MAX_VALUE) {
                throw new IllegalArgumentException("field '" + key + "' must be an integer in the 32-bit range");
            }
            return n.intValue();
        }
        try { return Integer.parseInt(val.toString()); }
        catch (NumberFormatException e) {
            throw new IllegalArgumentException("field '" + key + "' must be an integer");
        }
    }

    /** Optional double field; absent or null → {@code defaultValue}. */
    private double optDouble(Map<String, Object> body, String key, double defaultValue) {
        Object val = body.get(key);
        if (val == null) return defaultValue;
        if (val instanceof Number n) return n.doubleValue();
        try { return Double.parseDouble(val.toString()); }
        catch (NumberFormatException e) {
            throw new IllegalArgumentException("field '" + key + "' must be a number");
        }
    }

    /** Optional double field; null → null (no-filter semantics, e.g. min_confidence). */
    private Double optDoubleOrNull(Map<String, Object> body, String key) {
        Object val = body.get(key);
        if (val == null) return null;
        if (val instanceof Number n) return n.doubleValue();
        try { return Double.parseDouble(val.toString()); }
        catch (NumberFormatException e) {
            throw new IllegalArgumentException("field '" + key + "' must be a number");
        }
    }

    /** Optional boolean field; absent or null → {@code defaultValue}. */
    /**
     * The first {@code max} code points of {@code text} (nexus-tao37): a cut never splits a surrogate pair.
     * Returns {@code text} itself when it is already short enough.
     */
    public static String capCodePoints(String text, int max) {
        if (text == null || text.length() <= max) {
            return text;
        }
        if (text.codePointCount(0, text.length()) <= max) {
            return text;
        }
        return text.substring(0, text.offsetByCodePoints(0, max));
    }

    private boolean optBool(Map<String, Object> body, String key, boolean defaultValue) {
        Object val = body.get(key);
        if (val == null) return defaultValue;
        if (val instanceof Boolean b) return b;
        return Boolean.parseBoolean(val.toString());
    }

    /** Optional string field; null/blank → null (no-filter semantics for combined queries). */
    private String optString(Map<String, Object> body, String key) {
        Object val = body.get(key);
        if (val == null) return null;
        String s = val.toString();
        return s.isBlank() ? null : s;
    }

    /**
     * The optional {@code rerank_max_candidates} request field: score at most this many
     * rows, see {@link RerankStage#apply(String, List, Integer, Integer)}. Absent means
     * score every row. Like {@code rerank_top_k} it is a caller error (400) without
     * {@code "rerank": true}, and below 1.
     */
    private Integer optRerankMaxCandidates(Map<String, Object> body, boolean rerank) {
        Integer v = optInteger(body, "rerank_max_candidates");
        if (v == null) return null;
        if (!rerank) {
            throw new IllegalArgumentException(
                    "rerank_max_candidates requires \"rerank\": true — set both or neither");
        }
        if (v < 1) {
            throw new IllegalArgumentException(
                    "field 'rerank_max_candidates' must be at least 1, got " + v);
        }
        return v;
    }

    /**
     * The optional {@code rerank_skip_ids} request field of {@code /hybrid-search} (GH #1716): ids of rows the
     * caller already holds, which are not scored, see {@link RerankStage#applySkipping}. Absent or null means
     * none, and then no cap applies either. An empty list is present: the caller opts in with nothing to skip.
     * Like {@code rerank_max_candidates} it is a caller error (400) without {@code "rerank": true}, and when
     * it is not a list of strings.
     */
    private Set<String> optRerankSkipIds(Map<String, Object> body, boolean rerank) {
        Object val = body.get("rerank_skip_ids");
        if (val == null) return null;
        if (!rerank) {
            throw new IllegalArgumentException(
                    "rerank_skip_ids requires \"rerank\": true — set both or neither");
        }
        if (!(val instanceof List<?> list)) {
            throw new IllegalArgumentException("field 'rerank_skip_ids' must be a list of strings");
        }
        Set<String> ids = new java.util.HashSet<>(list.size() * 2);
        for (Object item : list) {
            if (!(item instanceof String id)) {
                throw new IllegalArgumentException("field 'rerank_skip_ids' must be a list of strings");
            }
            ids.add(id);
        }
        return ids;
    }

    /** Optional integer field; null → null (no-filter on that dimension). */
    private Integer optInteger(Map<String, Object> body, String key) {
        Object val = body.get(key);
        if (val == null) return null;
        if (val instanceof Number n) return n.intValue();
        try { return Integer.parseInt(val.toString()); }
        catch (NumberFormatException e) {
            throw new IllegalArgumentException("field '" + key + "' must be an integer");
        }
    }

    /**
     * {@link #requireQueryParam} without the missing-param throw: {@code null} when the
     * key is absent or blank. A malformed percent-encoding still propagates from
     * {@code URLDecoder.decode} (an {@code IllegalArgumentException} the handler maps to
     * a 400), never folded into "absent": a broken query must not silently widen a
     * {@code lifecycle_state=live} request into the full inventory.
     */
    private String optionalQueryParam(HttpExchange ex, String key) {
        String raw = ex.getRequestURI().getRawQuery();
        if (raw == null) return null;
        for (String pair : raw.split("&")) {
            int eq = pair.indexOf('=');
            if (eq <= 0) continue;
            String k = java.net.URLDecoder.decode(pair.substring(0, eq), java.nio.charset.StandardCharsets.UTF_8);
            if (!k.equals(key)) continue;
            String v = java.net.URLDecoder.decode(pair.substring(eq + 1), java.nio.charset.StandardCharsets.UTF_8);
            return v.isBlank() ? null : v;
        }
        return null;
    }

    private String requireQueryParam(HttpExchange ex, String key) {
        String raw = ex.getRequestURI().getRawQuery();
        if (raw != null) {
            for (String pair : raw.split("&")) {
                int eq = pair.indexOf('=');
                if (eq > 0) {
                    String k = java.net.URLDecoder.decode(pair.substring(0, eq), java.nio.charset.StandardCharsets.UTF_8);
                    if (k.equals(key)) {
                        String v = java.net.URLDecoder.decode(pair.substring(eq + 1), java.nio.charset.StandardCharsets.UTF_8);
                        if (!v.isBlank()) return v;
                    }
                }
            }
        }
        throw new IllegalArgumentException("missing required query param: " + key);
    }

    private void requireMethod(HttpExchange ex, String actual, String expected) throws IOException {
        if (!expected.equalsIgnoreCase(actual)) {
            HttpUtil.send(ex, 405, "{\"error\":\"method not allowed\"}");
            throw new SkipHandlerException();
        }
    }

    private String json(Object obj) {
        try { return MAPPER.writeValueAsString(obj); }
        catch (Exception e) {
            log.error("event=json_serialize_error", e);
            return "{\"error\":\"serialization failed\"}";
        }
    }

    private static final class SkipHandlerException extends RuntimeException {
        SkipHandlerException() { super(null, null, true, false); }
    }
}
