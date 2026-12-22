// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.datamove.Gate3;
import static dev.nexus.service.vectors.SearchFunctions.plainSearchFn;
import static dev.nexus.service.vectors.SearchFunctions.manifestSearchFn;
import static dev.nexus.service.vectors.SearchFunctions.chashAllowedSearchFn;
import static dev.nexus.service.vectors.SearchFunctions.textGatedByChashFn;
import static dev.nexus.service.vectors.SearchFunctions.textGatedAllowedFn;
import static dev.nexus.service.vectors.SearchFunctions.textGatedHnswFirstFn;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.ChashHex;
import dev.nexus.service.db.CollectionIdReads;
import dev.nexus.service.db.CollectionIds;
import dev.nexus.service.db.CollectionRegistry;
import dev.nexus.service.db.CollectionRow;
import dev.nexus.service.db.ModelPartitions;
import dev.nexus.service.db.DeadlockRetry;
import dev.nexus.service.db.GcCollectionReads;
import dev.nexus.service.db.PgSession;
import dev.nexus.service.db.RenameFollow;
import dev.nexus.service.jooq.binding.Vector;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.db.UnregisteredCollectionException;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.JSONB;
import org.jooq.Record;
import org.jooq.Result;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNK_IS_REAPABLE;
import static dev.nexus.service.jooq.nexus.Tables.CHUNK_LIVE_OWNERS_BY_ID;
import static dev.nexus.service.jooq.nexus.Tables.CHUNK_ORPHANED_AT;
// RDR-191 Phase 4 (nexus-o8dil.16/.18): chunks_384/768/1024 collapsed into the
// single nexus.chunks table (three nullable embedding_<dim> columns) --
// CHUNKS_384/CHUNKS_768/CHUNKS_1024 no longer exist as generated jOOQ Table
// constants (only CHUNKS does; see DimTables' class javadoc for the single-
// authority rationale). Every former per-table reference in this file now
// resolves through CHUNKS (dim-agnostic table identity) plus, where an
// embedding column specifically is needed, DimTables.embeddingColumn(dim) /
// DimTables.CHUNKS.get(dim) for the typed accessor.
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.COLLECTION_VECTOR_STATS;
import static dev.nexus.service.jooq.nexus.Tables.GC_AUDIT;
import static dev.nexus.service.jooq.nexus.Tables.GC_EXPIRE_QUARANTINE;
import static dev.nexus.service.jooq.nexus.Tables.GC_EXPIRE_QUARANTINE_BOUNDED;
import static dev.nexus.service.jooq.nexus.Tables.QUARANTINE_RESTORE_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.GC_QUARANTINE_ORPHANS;
import static dev.nexus.service.jooq.nexus.Tables.GC_QUARANTINE_ORPHANS_BOUNDED;
import static dev.nexus.service.jooq.nexus.Tables.GC_QUARANTINE_ORPHANS_FLOORED;
import static dev.nexus.service.jooq.nexus.Tables.GC_RESTORE_REREFERENCED_BOUNDED;
import dev.nexus.service.jooq.nexus.Routines;
// nexus-zrcj7: plain_search_<dim> (vectors-009) retires searchWithTokens's raw SQL onto
// an inlinable schema function, the same generated-function-table idiom as every sibling
// combined-query shape above.
// nexus-zrcj7 (coordinator finding, T2 [24216]): restores the lcogi/x7z7l selectivity-
// aware two-branch dispatch (vectors-011) -- the HNSW-first fallback is a table-valued
// function like every sibling. text_gated_search_<dim> (the retired single-materializing-
// CTE design) was deleted outright (T2 critic follow-up, 2026-09-04): zero production
// callers once this dispatch existed.
// nexus-zrcj7 (T2 [24219] critique finding B, single-gate-eval restored): text_gated_search_by_chash_<dim> ranks
// ONLY over the text_gate_probe_<dim> chash set (the probe helpers live in LexicalGateProbe) -- no second
// text-gate evaluation.
// nexus-p89h4 / nexus-6pfgb.25 (vectors-041): the one search function that also tests an EXISTS on the catalog
// manifest, serving plain search, the dense text gate and the selective chash set.
import static dev.nexus.service.jooq.nexus.Tables.MANIFEST_ADMITS_CHUNK;
import static dev.nexus.service.jooq.nexus.Tables.MANIFEST_QUALIFYING_HITS;
import static dev.nexus.service.jooq.nexus.Tables.MANIFEST_QUALIFYING_HITS_BY_ID;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Optional;
import java.util.PriorityQueue;
import java.util.Set;
import java.util.concurrent.Executors;
import java.util.concurrent.Semaphore;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.atomic.AtomicReference;
import java.util.regex.Pattern;

/**
 * RDR-155 Phase 2 - vector operations repository backed by pgvector
 * ({@code nexus.chunks_384} / {@code nexus.chunks_768} / {@code nexus.chunks_1024})
 * instead of Chroma.
 *
 * <p>Implemented by P2.2 (bead nexus-tqeg6) against the locked P2.1 contract suite
 * ({@code PgVectorRepositoryContractTest}, bead nexus-duf53).
 *
 * <p>Contract (RDR-155 Proposed Solution / Query path):
 * <ul>
 *   <li><strong>Tenant scoping.</strong> Every operation takes an explicit {@code tenant}
 *       and executes inside {@link TenantScope#withTenant} so the {@code nexus.tenant} GUC
 *       stamps the transaction and FORCE RLS scopes every row. Unlike the Chroma-backed
 *       {@code VectorRepository} (deleted at RDR-155 P4b; collection names were the access boundary there), RLS is
 *       the tenant boundary here.
 *   <li><strong>Runtime per-dim dispatch.</strong> The collection-name embedding-model
 *       segment (RDR-103 collection-name authority, third {@code __}-separated segment)
 *       selects the physical table: {@code voyage-code-3} / {@code voyage-context-3} /
 *       {@code voyage-3} to {@code chunks_1024}; {@code bge-base-en-v15-768} to
 *       {@code chunks_768}; {@code minilm-l6-v2-384} to {@code chunks_384}. Unknown model
 *       segments FAIL LOUD ({@link IllegalArgumentException}) - never a silent fallback
 *       (RDR-109 hazard class).
 *   <li><strong>Collection is a column.</strong> Multi-collection reads are a filtered
 *       union ({@code collection IN (...)}), not N separate stores.
 *   <li><strong>Server-side embed unchanged.</strong> Chunk TEXT comes in; this class embeds
 *       via the injected embedders and stores the vector. This is a storage/ANN swap, not a
 *       chunking/embedding rewrite: texts pass through verbatim with exactly ONE carve-out —
 *       NUL (0x00) bytes are stripped from chunk text and metadata strings before embed+bind,
 *       because Postgres {@code text}/{@code jsonb} physically cannot store them (Chroma and
 *       SQLite tolerated them; bead nexus-rvfwj). For NUL-bearing chunks the stored text and
 *       its embedding therefore differ from the Chroma-era original by NUL removal only; the
 *       chash remains the caller's identity and is never recomputed from the stored text.
 *       All other content is stored verbatim.
 *       <strong>Wiring caveat (Seam B):</strong> collection-aware routing only happens
 *       through the {@link EmbedderRouter} constructor - {@code EmbedderRouter.embed()}
 *       (the plain {@link Embedder} interface) always falls back to ONNX regardless of
 *       collection. Production wiring MUST use the router constructor (exactly like the
 *       Chroma {@code VectorRepository} did); wiring a router through the plain-Embedder
 *       constructor would produce 384-dim ONNX vectors for 1024-dim collections (caught
 *       fail-loud by the dim check, but only at the first upsert). With the router
 *       constructor the embedding path is identical to the Chroma path's
 *       {@code embedForCollection}, so the RDR-152 Phase 3 Seam B embedding-equivalence
 *       parity gate stays the verification seam - not waived.
 *   <li><strong>Manifest join (RDR-108).</strong> {@link #fetchDocumentChunks} resolves
 *       {@code catalog_documents.tumbler -> catalog_document_chunks(collection, chash) ->
 *       chunks_<dim>} entirely in-database, replacing the cross-store lookup. Referential
 *       integrity is application-enforced (RDR-155 P1.G decision,
 *       T2 nexus_rdr/155-manifest-fk-decision): the write paths enforce existence, and the
 *       read path fails loud on unresolvable manifest rows instead of silently returning
 *       a partial document.
 *   <li><strong>Filtered-ANN session setting.</strong> {@link #search} runs with
 *       {@code SET LOCAL hnsw.iterative_scan = 'relaxed_order'} so HNSW keeps scanning
 *       past {@code ef_search} when RLS + collection + metadata predicates narrow the
 *       candidate set (RDR-155 research resolution; txn-local, pool-safe - same
 *       {@code SET LOCAL} discipline as the TenantScope GUC stamp).
 * </ul>
 *
 * <p>The Chroma-backed {@code VectorRepository} stays RUNNABLE through Phase 3 as the
 * hybrid-parity comparand (plan invariant 3); Phase 4a retires it.
 *
 * <p><strong>P4a seam note:</strong> this class shares no interface with the Chroma
 * {@code VectorRepository} and its methods take an explicit {@code tenant} first parameter
 * (RLS is the tenant boundary here; Chroma had none). The Phase 4a serving cutover must
 * either introduce a port interface or rewrite {@code VectorHandler}'s call sites - it is
 * NOT a drop-in substitution. Recorded on the P4a impl bead (nexus-1k8s1).
 */
public final class PgVectorRepository {

    private static final Logger log = LoggerFactory.getLogger(PgVectorRepository.class);

    /**
     * The name column of {@code nexus.chunks} as the conflict target of the pre-latch name key (RDR-229 P4.1 A3b, nexus-p2m1x.35). Built by name,
     * not read from the table's typed handle, so it names the column only in the one statement that arbitrates on it; that arm runs only while gate 3 has
     * not latched, and P4.1's drop of the column requires the latch.
     */
    private static final org.jooq.Field<String> CHUNK_NAME_KEY_COLUMN = DSL.field(DSL.name("collection"), String.class);

    /** {@link #CHUNK_NAME_KEY_COLUMN}, for the other chunk upsert that arbitrates on the name key before the latch (the combined write's, in {@code CatalogRepository}). */
    public static org.jooq.Field<String> chunkNameKeyColumn() {
        return CHUNK_NAME_KEY_COLUMN;
    }

    private static final ObjectMapper MAPPER = new ObjectMapper();

    private static final TypeReference<Map<String, Object>> MAP_TYPE = new TypeReference<>() {};

    /**
     * Test-visibility hook (S1, RDR-169 G5; reshaped by nexus-6pfgb.26): counts invocations of {@link
     * #ownersByChash}, the manifest owner lookup behind every chunk-level search row's span and {@code
     * source_uri}. Cross-package integration tests (e.g. {@code dev.nexus.service.BridgeAddressFieldsTest})
     * assert that one search window costs exactly ONE lookup, however many rows or collections it spans,
     * and a get-envelope without {@code include_source_uri} none. Private with read/reset accessors (wave
     * review: as a public mutable field, any caller could {@code set()} it and corrupt whatever a concurrent
     * test asserts). Production code never reads it.
     */
    private final AtomicInteger ownerLookupCalls = new AtomicInteger();

    /** Test-only instrumentation read — see {@link #ownerLookupCalls}. */
    public int ownerLookupCallCount() {
        return ownerLookupCalls.get();
    }

    /** Test-only instrumentation reset — see {@link #ownerLookupCalls}. */
    public void resetOwnerLookupCallsForTests() {
        ownerLookupCalls.set(0);
    }

    /**
     * Test-visibility hook (RDR-181, bead nexus-f0r8p.3): counts invocations of
     * {@link #resolveNeedEmbedIdx} — i.e. how many times the existence-SELECT +
     * have-vector-UPDATE existence-partition transaction actually ran. Lets
     * integration tests assert that {@code forceReEmbed=true} bypasses the
     * existence check ENTIRELY (count stays 0) rather than merely inferring it
     * from the embedder's call count. Same read/reset-accessor shape as
     * {@link #ownerLookupCalls} — production code never reads it.
     */
    private final AtomicInteger existenceSelectCalls = new AtomicInteger();

    /** Test-only instrumentation read — see {@link #existenceSelectCalls}. */
    public int existenceSelectCallCount() {
        return existenceSelectCalls.get();
    }

    /** Test-only instrumentation reset — see {@link #existenceSelectCalls}. */
    public void resetExistenceSelectCallsForTests() {
        existenceSelectCalls.set(0);
    }

    /**
     * Test-only interleaving seam (RDR-181, bead nexus-f0r8p.4): an optional callback
     * invoked by {@link #resolveNeedEmbedIdx} immediately after the existence SELECT
     * resolves (the have-vector/need-embed partition is computed) and BEFORE the
     * have-vector UPDATE loop begins. This is the exact window the RDR's Risks and
     * Mitigations section describes — chash H is confirmed present by the SELECT, then
     * a concurrent orphan-GC {@link #delete} of H can commit, then the have-vector
     * UPDATE runs and must observe 0 affected rows (self-healing reroute to need-embed,
     * never silent loss). Production code has no way to pause a transaction
     * deterministically at this point, and the regression test proving the self-heal
     * is safe cannot rely on {@code Thread.sleep} timing (flaky) — so this hook exists
     * purely to let {@code PgVectorEmbedSkipGcRaceTest} block the writer thread here
     * while a second thread's concurrent delete commits, then release it.
     *
     * <p>Default {@code null} (no-op): every call site does a single null-check before
     * invoking it, costing nothing when unset. Never read or written by production
     * code. A package-private setter would not reach the test class — it lives in
     * {@code dev.nexus.service}, this repository in {@code dev.nexus.service.vectors} —
     * so the setter is {@code public}, following the same public-accessor shape already
     * established by {@link #ownerLookupCalls} / {@link #existenceSelectCalls}.
     */
    private volatile Runnable afterExistencePartitionHookForTests;

    /**
     * Test-only: install (or clear with {@code null}) the post-existence-partition
     * pause hook — see {@link #afterExistencePartitionHookForTests}.
     */
    public void setAfterExistencePartitionHookForTests(Runnable hook) {
        this.afterExistencePartitionHookForTests = hook;
    }

    /**
     * Test-only seam (RDR-222 Phase 1, bead nexus-yye8l.5): invoked INSIDE the one {@code withTenant}
     * transaction of {@link #quarantineOrphansBounded}, {@link #quarantineOrphansFloored},
     * {@link #restoreRereferencedBounded} and {@link #expireQuarantineBounded}, after the SQL function call has
     * returned and before the ledger marker runs, so a test can hold a sweep open (its row moves uncommitted, its ledger row still
     * {@code in_flight}) while it reads the status route or sends a second same-key request.
     * Default {@code null}: one null-check per sweep, nothing when unset. Never read or written by
     * production code.
     */
    private volatile Runnable afterSweepSqlHookForTests;

    /** Test-only: install (or clear with {@code null}) the in-transaction sweep pause hook. */
    public void setAfterSweepSqlHookForTests(Runnable hook) {
        this.afterSweepSqlHookForTests = hook;
    }

    private void runAfterSweepSqlHook() {
        Runnable hook = afterSweepSqlHookForTests;
        if (hook != null) hook.run();
    }

    /**
     * RDR-222 Phase 1 (bead nexus-yye8l.5): runs INSIDE a sweep's one {@code withTenant} transaction, after the
     * SQL function call, with the outcome record. A keyed request passes one that builds the response body and
     * calls {@code RequestLedger.commitMarker(ctx, ...)}, so the mutation and the stored response commit or roll
     * back together; an exception from it (a lost lease, {@code LedgerMarkerLost}) rolls the sweep back. An
     * unkeyed request passes {@link #none()}.
     */
    @FunctionalInterface
    public interface LedgerMarker<O> {
        void mark(DSLContext ctx, O outcome);

        /** The marker of an unkeyed call: does nothing. */
        static <O> LedgerMarker<O> none() {
            return (ctx, outcome) -> { };
        }
    }

    /**
     * Test-only interleaving seam (RDR-222 Phase 0 fix round, bead nexus-ulrjq,
     * finding 2): an optional callback invoked in {@link #upsertChunksInternal}
     * immediately after {@link #resolveNeedEmbedIdx} returns — {@code insertIdx}
     * and the original-absentee set are finalized, but embedding and the final
     * INSERT have not run yet — so a test can force a chash resolved via the
     * ZERO-ROW have-vector reroute (present at the existence SELECT, deleted
     * before the have-vector UPDATE, self-healed into need-embed) to hit a REAL
     * {@code ON CONFLICT} on the final INSERT below: recreate the row here, from
     * a second connection, while this thread is paused. Proves the raced-embed
     * count excludes that chash (it was never in the original-absentee set — see
     * {@link NeedEmbedResolution}) even though its INSERT genuinely conflicts.
     * No equivalent hook is needed for the content-divergent case: a
     * content-divergent chash's final INSERT conflicts DETERMINISTICALLY (the
     * chash already exists, by definition), no interleaving required.
     *
     * <p>Default {@code null} (no-op), same shape as {@link
     * #afterExistencePartitionHookForTests}. Never read or written by
     * production code.
     */
    private volatile Runnable afterNeedEmbedResolvedHookForTests;

    /**
     * Test-only: install (or clear with {@code null}) the post-need-embed-
     * resolution pause hook — see {@link #afterNeedEmbedResolvedHookForTests}.
     */
    public void setAfterNeedEmbedResolvedHookForTests(Runnable hook) {
        this.afterNeedEmbedResolvedHookForTests = hook;
    }

    /**
     * Pairs a value with the embedding token count consumed to produce it (bead nexus-ehc4q).
     *
     * <p>Returned by the {@code *WithTokens} sibling methods so the caller (VectorHandler)
     * receives the token count as a plain return value rather than via a side-channel.
     * Tokens = 0 means the embedder does not report billable usage (e.g. ONNX local-mode).
     *
     * <p><strong>{@code skippedCollections} (RDR-204 Phase 2 fix round 2, nexus-ft04v.16
     * fix round 2, S1 -- diff-scoped critic Significant finding).</strong> Populated by
     * the five multi-collection fan-out read methods ({@link #searchWithTokens}, {@link
     * #hybridSearchWithTokens}, {@link #searchMetadataScopedWithTokens}, {@link
     * #searchAspectScopedWithTokens}, {@link #searchGraphHopWithTokens}) with any name
     * {@link #registeredSurvivors} dropped from the fan-out -- never {@code null}, empty
     * when nothing was dropped. Before this, a dropped name was visible only in the
     * server's structured warning log; this return-value side channel is how the CALLER
     * (VectorHandler, then the HTTP response) can see it too. The 2-arg constructor keeps
     * every existing {@code new Tokened<>(value, tokens)} call site (single-collection
     * routes, writes) compiling unchanged, with an empty list.
     *
     * <p>{@code queryVector} (nexus-4lnn1.1.3, RDR-230): the query vector the search computed with the collection it may
     * enter the recall canary's query ring. Set by {@link #searchWithTokens}, {@link #hybridSearchWithTokens} and the four
     * scoped searches ({@link #searchMetadataScopedWithTokens}, {@link #searchTopicScopedWithTokens}, {@link
     * #searchGraphHopWithTokens}, {@link #searchAspectScopedWithTokens}); {@code null} everywhere else, and {@code null}
     * on any of those routes that returned before it computed a vector. The handler passes it to {@link
     * PciQueryRing#admit} after the response is sent.
     */
    public record Tokened<T>(T value, long tokens, List<String> skippedCollections, QueryVector queryVector) {
        public Tokened(T value, long tokens) {
            this(value, tokens, List.of(), null);
        }

        public Tokened(T value, long tokens, List<String> skippedCollections) {
            this(value, tokens, skippedCollections, null);
        }
    }

    private final TenantScope    tenantScope;
    private final Embedder       docEmbedder;
    private final Embedder       queryEmbedder;
    private final EmbedderRouter docRouter;      // nullable; preferred over docEmbedder
    private final EmbedderRouter queryRouter;    // nullable; preferred over queryEmbedder
    /** RDR-227: valid per-collection indexes, consulted to choose {@code hnsw.ef_search}; never null. */
    private final PciIndexSet    pciIndexes;
    /** RDR-227: the sampled check that the planner still reaches a per-collection index; never null. */
    private final PciPlanCheck   planCheck;
    /**
     * RDR-229 P3.5c (nexus-p2m1x.25), item 6 "Readers during the stamp": the gate-3 signal. Read on every call, never cached
     * ({@link Gate3#holds()}): from gate 3 the upsert arbitrates on the id key and every reader selects by {@code collection_id}
     * (the {@code <name>_by_id} SQL twins), before it the name path stays exactly as it was. Every constructor that takes no
     * gate leaves {@link Gate3#never()}.
     */
    private final Gate3 gate3;


    /**
     * The RLS-stamping gateway this repository was constructed with (RDR-204 Phase 2,
     * bead nexus-ft04v.16) — exposed so a caller holding this repository but no
     * {@link TenantScope} of its own (e.g. {@code VectorHandler}'s {@code
     * /v1/vectors/embed} parity route) can still call {@link
     * EmbedderRouter#embedForCollectionWithUsage} directly, which now needs one for
     * its {@link CollectionRegistry} cache-miss fallback.
     */
    public TenantScope tenantScope() {
        return tenantScope;
    }

    /**
     * Effective cap on {@link #getAllMetadata} result size — see {@link
     * #GET_ALL_METADATA_MAX_ROWS}. Fixed for the lifetime of the instance at
     * construction time: every public constructor wires this to {@link
     * #GET_ALL_METADATA_MAX_ROWS}; only the package-private test-only
     * constructor overloads (see {@code PgVectorRepositoryGetAllMetadataCapBoundaryTest})
     * pass a smaller value so the cap-crossing/raises-not-truncates property
     * can be exercised for real against a handful of rows instead of
     * 200,001. Converted from a mutable test-setter field to this {@code
     * final} constructor-injected field per substantive critique 2026-08-10
     * finding 1 (T2 nexus/chroma-residue-C1-T0.1-critique-2026-08-10) — this
     * repo serves live requests and the project convention is constructor
     * injection, no mutable test hooks on production classes.
     */
    private final int getAllMetadataMaxRows;

    /**
     * Simple constructor: no collection-aware routing (single fixed embedder - test
     * fixtures and a single-model engine).
     *
     * @param tenantScope   the ONLY DSLContext factory - every operation runs inside
     *                      {@code withTenant(tenant, ...)}
     * @param docEmbedder   embedder for document indexing (input_type="document")
     * @param queryEmbedder embedder for query search (input_type="query"); may be the
     *                      same instance
     */
    public PgVectorRepository(TenantScope tenantScope, Embedder docEmbedder,
                              Embedder queryEmbedder) {
        this(tenantScope, docEmbedder, queryEmbedder, GET_ALL_METADATA_MAX_ROWS, PciIndexSet.NONE,
             PciPlanCheck.production(), Gate3.never());
    }

    /** {@link #PgVectorRepository(TenantScope, Embedder, Embedder)} with the gate-3 signal (RDR-229 P3.5c). */
    public PgVectorRepository(TenantScope tenantScope, Embedder docEmbedder, Embedder queryEmbedder, Gate3 gate3) {
        this(tenantScope, docEmbedder, queryEmbedder, GET_ALL_METADATA_MAX_ROWS, PciIndexSet.NONE,
             PciPlanCheck.production(), gate3);
    }

    /** The per-collection index set and the gate-3 signal (RDR-229 P3.5c): the production wiring of the embedder-only form (tests). */
    public PgVectorRepository(TenantScope tenantScope, Embedder docEmbedder, Embedder queryEmbedder,
                              PciIndexSet pciIndexes, Gate3 gate3) {
        this(tenantScope, docEmbedder, queryEmbedder, GET_ALL_METADATA_MAX_ROWS, pciIndexes,
             PciPlanCheck.production(), gate3);
    }

    /**
     * The PRODUCTION wiring with the gate-3 signal (RDR-229 P3.5c): {@link #PgVectorRepository(TenantScope, EmbedderRouter,
     * EmbedderRouter, PciIndexSet)} and {@code gate3}, which Main builds once over the completion check's latched gate 3.
     */
    public PgVectorRepository(TenantScope tenantScope, EmbedderRouter docRouter, EmbedderRouter queryRouter,
                              PciIndexSet pciIndexes, Gate3 gate3) {
        this(tenantScope, docRouter, queryRouter, GET_ALL_METADATA_MAX_ROWS, pciIndexes,
             PciPlanCheck.production(), gate3);
    }

    /** {@link #PgVectorRepository(TenantScope, Embedder, Embedder)} with the per-collection index set (RDR-227). */
    public PgVectorRepository(TenantScope tenantScope, Embedder docEmbedder,
                              Embedder queryEmbedder, PciIndexSet pciIndexes) {
        this(tenantScope, docEmbedder, queryEmbedder, GET_ALL_METADATA_MAX_ROWS, pciIndexes,
             PciPlanCheck.production(), Gate3.never());
    }

    /**
     * Package-private overload with the plan check's sampling interval and plan source, so a test can sample every
     * arm and read or break the EXPLAIN (RDR-227). Production takes the other constructors, which use
     * {@link PciPlanCheck#production()}.
     */
    PgVectorRepository(TenantScope tenantScope, Embedder docEmbedder,
                       Embedder queryEmbedder, PciIndexSet pciIndexes, PciPlanCheck planCheck) {
        this(tenantScope, docEmbedder, queryEmbedder, GET_ALL_METADATA_MAX_ROWS, pciIndexes, planCheck, Gate3.never());
    }

    /**
     * Package-private test-only overload of the simple constructor — see
     * {@link #getAllMetadataMaxRows}. Production code always goes through the
     * public 3-arg constructor above, which fixes the cap at {@link
     * #GET_ALL_METADATA_MAX_ROWS}; only {@code
     * PgVectorRepositoryGetAllMetadataCapBoundaryTest} (same package) calls
     * this overload, with a small cap so the raises-not-truncates property at
     * the boundary can be exercised for real against a handful of rows
     * instead of 200,001 (substantive critique 2026-08-10 finding 1, T2
     * nexus/chroma-residue-C1-T0.1-critique-2026-08-10).
     */
    PgVectorRepository(TenantScope tenantScope, Embedder docEmbedder,
                       Embedder queryEmbedder, int getAllMetadataMaxRows) {
        this(tenantScope, docEmbedder, queryEmbedder, getAllMetadataMaxRows, PciIndexSet.NONE,
             PciPlanCheck.production(), Gate3.never());
    }

    private PgVectorRepository(TenantScope tenantScope, Embedder docEmbedder,
                               Embedder queryEmbedder, int getAllMetadataMaxRows, PciIndexSet pciIndexes,
                               PciPlanCheck planCheck, Gate3 gate3) {
        this.gate3         = java.util.Objects.requireNonNull(gate3, "gate3");
        this.tenantScope   = tenantScope;
        this.docEmbedder   = docEmbedder;
        this.queryEmbedder = queryEmbedder;
        this.docRouter     = null;
        this.queryRouter   = null;
        this.getAllMetadataMaxRows = getAllMetadataMaxRows;
        this.pciIndexes    = java.util.Objects.requireNonNull(pciIndexes, "pciIndexes");
        this.planCheck     = java.util.Objects.requireNonNull(planCheck, "planCheck");
    }

    /**
     * Collection-aware constructor - the PRODUCTION wiring (Seam B). Routes each
     * embed call by collection prefix via {@link EmbedderRouter#embedForCollection},
     * exactly like the Chroma {@code VectorRepository} path.
     *
     * @param tenantScope the ONLY DSLContext factory
     * @param docRouter   collection-aware embedder router for document indexing
     * @param queryRouter collection-aware embedder router for query embedding
     */
    public PgVectorRepository(TenantScope tenantScope, EmbedderRouter docRouter,
                              EmbedderRouter queryRouter) {
        this(tenantScope, docRouter, queryRouter, GET_ALL_METADATA_MAX_ROWS, PciIndexSet.NONE,
             PciPlanCheck.production(), Gate3.never());
    }

    /** {@link #PgVectorRepository(TenantScope, EmbedderRouter, EmbedderRouter)} with the per-collection index set (RDR-227). */
    public PgVectorRepository(TenantScope tenantScope, EmbedderRouter docRouter,
                              EmbedderRouter queryRouter, PciIndexSet pciIndexes) {
        this(tenantScope, docRouter, queryRouter, GET_ALL_METADATA_MAX_ROWS, pciIndexes,
             PciPlanCheck.production(), Gate3.never());
    }

    /**
     * Package-private test-only overload of the collection-aware constructor
     * — see {@link #getAllMetadataMaxRows}. Not used by any production call
     * site; kept symmetric with the simple-constructor overload above in
     * case a future test needs router-based wiring with a small cap.
     */
    PgVectorRepository(TenantScope tenantScope, EmbedderRouter docRouter,
                       EmbedderRouter queryRouter, int getAllMetadataMaxRows) {
        this(tenantScope, docRouter, queryRouter, getAllMetadataMaxRows, PciIndexSet.NONE,
             PciPlanCheck.production(), Gate3.never());
    }

    private PgVectorRepository(TenantScope tenantScope, EmbedderRouter docRouter,
                               EmbedderRouter queryRouter, int getAllMetadataMaxRows, PciIndexSet pciIndexes,
                               PciPlanCheck planCheck, Gate3 gate3) {
        this.gate3         = java.util.Objects.requireNonNull(gate3, "gate3");
        this.tenantScope   = tenantScope;
        this.docEmbedder   = docRouter;   // EmbedderRouter implements Embedder (default embed: its local member)
        this.queryEmbedder = queryRouter;
        this.docRouter     = docRouter;
        this.queryRouter   = queryRouter;
        this.getAllMetadataMaxRows = getAllMetadataMaxRows;
        this.pciIndexes    = java.util.Objects.requireNonNull(pciIndexes, "pciIndexes");
        this.planCheck     = java.util.Objects.requireNonNull(planCheck, "planCheck");
    }

    /**
     * Resolve the pgvector table dimension for a collection by reading its
     * {@code catalog_collections} row (RDR-204 Phase 2, bead nexus-ft04v.16 —
     * supersedes the RDR-103 model-SEGMENT parse this method used to do: the
     * row's own {@code dimension} — COALESCEd from {@code embedding_models}
     * when {@code NULL}, see {@link dev.nexus.service.db.CollectionRegistry
     * #require} — is the authority now, never a segment split out of the
     * collection's name).
     *
     * <p><strong>DECISION — dim-scoping contract for reads (nexus-hz89h [T2 22539/22540],
     * nexus-3rprg).</strong> Since the chunks_384/768/1024 unification a collection's rows
     * CAN legitimately span two dims at once mid-migration (mirrors {@code
     * TaxonomyCentroidRepository}'s documented centroid-side stance; RDR-191 D1 hazard),
     * so "dispatched dim" (what this method resolves) and "every row currently under this
     * collection" are no longer the same set. That does NOT mean every read should be
     * scoped to the dispatched dim — the rule, settled once here rather than re-derived
     * per call site:
     * <ul>
     *   <li><strong>Reads of the {@code embedding_<dim>} column itself ARE dim-guarded</strong>
     *       ({@code .and(embedding().isNotNull())} / {@code embedding_<dim> IS NOT NULL}) —
     *       a foreign-dim row's embedding column is NULL there, and treating it as present
     *       is a genuine shape/correctness bug (an empty-but-present vector; a NULL-distance
     *       search result). Worked examples: {@link #getEmbeddings}; {@link #searchWithTokens}
     *       and {@link #hybridSearch} (nexus-74zvm, same guard applied to the raw-SQL rank
     *       queries).
     *   <li><strong>Every other read is deliberately DIM-AGNOSTIC</strong> — chash/text/
     *       metadata lookups, existence checks, row counts ({@link #get}, {@link #getWhere},
     *       {@link #getAllMetadata}, {@link #list}, {@link #delete}, {@link #count}). A
     *       chunk's text/metadata is collection content regardless of which dim populates
     *       it, and this agrees by construction with {@link #listCollections} (dim-agnostic
     *       DISTINCT scan) and {@link #collectionStats} (grouped by dim, then SUMMED across
     *       dim by the Python {@code list_collections()} for one name). Worked example —
     *       including the regression this reverses — at {@link #count}'s own DECISION.
     * </ul>
     * <p>Cross-method coherence a caller must still preserve: a list-then-getEmbeddings
     * pairing (e.g. {@code chunk_quarantine.py}) sees a SUPERSET of ids from the
     * dim-agnostic list call and a SUBSET back from the dim-guarded getEmbeddings call —
     * the alignment guard on that length mismatch is load-bearing, not a leftover.
     *
     * <p><strong>RESIDUAL DISCLOSURE, CLOSED (nexus-gjwhu, RDR-191 Phase 5).</strong> The
     * Java raw-SQL embedding-read sites in THIS class ({@link #getEmbeddings}, {@link
     * #searchWithTokens}, {@link #hybridSearch}) are guarded as of nexus-74zvm. The NINE
     * combined-query SQL functions this class delegates to ({@code
     * search_metadata_scoped_<dim>}, {@code search_graph_hop_<dim>}, {@code
     * search_topic_scoped_<dim>} — originally {@code
     * vectors-005-repoint-functions-views.xml}, called from {@link #searchMetadataScoped}/
     * {@link #searchGraphHop}/{@link #searchTopicScoped} and their token-aware siblings)
     * carried the SAME NULL-distance defect this class's own raw SQL had before
     * nexus-74zvm: no {@code embedding_<dim> IS NOT NULL} predicate on their distance
     * ORDER BY. Closed by {@code vectors-006-null-distance-guards.xml} (bead nexus-gjwhu,
     * a NEW Liquibase changeset layering the same guard onto each function via
     * {@code CREATE OR REPLACE FUNCTION} — the applied vectors-005 bodies are
     * checksum-frozen and were never edited in place). The dim-scoping contract above now
     * covers these nine functions too, end to end across every embedding-read surface in
     * this class's own SQL and its delegated functions.
     *
     * @param tenant     the tenant that owns {@code collection}
     * @param collection the collection to resolve a dispatch dimension for
     * @return 384, 768, or 1024 (or any other dimension a future model seeds)
     * @throws IllegalArgumentException if {@code collection} is null or blank
     * @throws dev.nexus.service.db.UnregisteredCollectionException if {@code collection}
     *         has no {@code catalog_collections} row (fail loud — no silent fallback
     *         dimension)
     */
    public int dimForCollection(String tenant, String collection) {
        if (collection == null || collection.isBlank()) {
            throw new IllegalArgumentException("collection must not be null or blank");
        }
        return CollectionRegistry.lookup(tenantScope, tenant, collection).dimension();
    }

    /**
     * The {@code lifecycle_state} of {@code collection}'s catalog row, empty when it has none (RDR-229 P2.5): what
     * the routes' quarantine refusals ask instead of testing the name prefix. Served from the registry cache when
     * the row is cached, else one single-column read ({@link CollectionRegistry#lifecycleState}); it never throws
     * for an unregistered name.
     */
    public Optional<String> lifecycleState(String tenant, String collection) {
        return CollectionRegistry.lifecycleState(tenantScope, tenant, collection);
    }

    /**
     * RDR-134 (code review I1): true when the registry says {@code collection} is a code collection, which a
     * {@code topic_route} never routes (it is searched unscoped and reads {@code skipped}). Read from the registered
     * content type, not the name: the engine does not parse collection names. The fan-out has already looked every
     * runnable collection up ({@link #dimForCollection}), so this is a cache read there.
     */
    private boolean isCodeCollection(String tenant, String collection) {
        return "code".equals(CollectionRegistry.lookup(tenantScope, tenant, collection).contentType());
    }

    /**
     * Server-side embed + upsert into the dispatched {@code chunks_<dim>} table.
     *
     * <p>Semantics pinned by the contract suite:
     * <ul>
     *   <li>Duplicate IDs within one batch collapse first-wins (matches
     *       {@code T3Database._write_batch} and the Chroma path).
     *   <li>Re-upserting an existing {@code (tenant, collection, chash)} updates
     *       {@code chunk_text}, {@code embedding}, and {@code metadata} in place
     *       (ON CONFLICT update - Chroma upsert semantics).
     *   <li>Empty {@code ids} is a no-op.
     *   <li>A vector whose dimension does not match the dispatched table fails loud
     *       and writes nothing.
     * </ul>
     *
     * @param tenant     tenant principal for RLS scoping
     * @param collection four-segment conformant collection name (drives dim dispatch)
     * @param ids        chunk natural IDs (the full sha256 hexdigest — the chash (RDR-180))
     * @param documents  chunk texts (embedded server-side)
     * @param metadatas  per-chunk metadata maps (stored as JSONB; may contain nulls)
     */
    /**
     * Token-aware sibling of {@link #upsertChunks} (bead nexus-ehc4q).
     * Returns the chunk IDs upserted alongside the embedding token count.
     * The token count is 0 when the embedder does not report billable usage
     * (e.g. ONNX local-mode; see {@link OnnxEmbedder#embedWithUsage}).
     */
    public Tokened<Integer> upsertChunksWithTokens(String tenant, String collection,
                                                    List<String> ids,
                                                    List<String> documents,
                                                    List<Map<String, Object>> metadatas) {
        return upsertChunksWithTokens(tenant, collection, ids, documents, metadatas, false);
    }

    /**
     * {@code forceReEmbed}-aware sibling (RDR-181, bead nexus-f0r8p.3): when
     * {@code true}, bypasses the existence-partition entirely (every chash embeds,
     * as if the collection had never been indexed) — the rare model-drift-within-
     * a-collection recompute, and the escape for the (0%-hit) first-index path
     * that would otherwise pay for a existence SELECT with no offsetting benefit.
     * Wired from {@code VectorHandler}'s {@code force_re_embed} request field.
     */
    public Tokened<Integer> upsertChunksWithTokens(String tenant, String collection,
                                                    List<String> ids,
                                                    List<String> documents,
                                                    List<Map<String, Object>> metadatas,
                                                    boolean forceReEmbed) {
        return upsertChunksWithTokens(tenant, collection, ids, documents, metadatas, forceReEmbed, List.of());
    }

    /**
     * {@code deleteKeys}-aware sibling (nexus-w94eo / nexus-y8xjh): every row this
     * call writes, whether through the insert's {@code ON CONFLICT DO UPDATE} or the
     * have-vector metadata-only branch, first loses the named top-level keys from its
     * STORED metadata, then gets this call's metadata merged on top (see {@link
     * #mergeMetadata}). Wired from {@code VectorHandler}'s {@code delete_keys} request
     * field. A full-rewrite writer names the keys it dropped as empty, so a stale
     * value from an earlier write cannot outlive the rewrite now that writes merge
     * instead of replacing.
     */
    public Tokened<Integer> upsertChunksWithTokens(String tenant, String collection,
                                                    List<String> ids,
                                                    List<String> documents,
                                                    List<Map<String, Object>> metadatas,
                                                    boolean forceReEmbed,
                                                    List<String> deleteKeys) {
        return upsertChunksWithTokens(tenant, collection, ids, documents, metadatas, forceReEmbed,
                deleteKeys, null);
    }

    /**
     * Ownership-guarded sibling (RDR-223 Phase 3 Step 2, nexus-z0o2p.24): {@code guard} non-null
     * asks for the "every chash has a live manifest row" check before anything is embedded or
     * written (see {@link #checkOwnership}); {@code null} is the unguarded write every other
     * caller keeps.
     */
    public Tokened<Integer> upsertChunksWithTokens(String tenant, String collection,
                                                    List<String> ids,
                                                    List<String> documents,
                                                    List<Map<String, Object>> metadatas,
                                                    boolean forceReEmbed,
                                                    List<String> deleteKeys,
                                                    OwnershipGuard guard) {
        long[] tokensOut = {0L};
        upsertChunksInternal(tenant, collection, ids, documents, metadatas, tokensOut, null, forceReEmbed,
                deleteKeys, guard);
        return new Tokened<>(ids.size(), tokensOut[0]);
    }

    /** Delegates to {@link #upsertChunksInternal}; discards the token count. */
    public void upsertChunks(String tenant, String collection,
                             List<String> ids,
                             List<String> documents,
                             List<Map<String, Object>> metadatas) {
        upsertChunksInternal(tenant, collection, ids, documents, metadatas, null, null, false, List.of(),
                null);
    }

    /** {@code forceReEmbed}-aware sibling of {@link #upsertChunks} — see {@link #upsertChunksWithTokens(String, String, List, List, List, boolean)}. */
    public void upsertChunks(String tenant, String collection,
                             List<String> ids,
                             List<String> documents,
                             List<Map<String, Object>> metadatas,
                             boolean forceReEmbed) {
        upsertChunksInternal(tenant, collection, ids, documents, metadatas, null, null, forceReEmbed,
                List.of(), null);
    }

    /** {@code deleteKeys}-aware sibling of {@link #upsertChunks} — see {@link #upsertChunksWithTokens(String, String, List, List, List, boolean, List)}. */
    public void upsertChunks(String tenant, String collection,
                             List<String> ids,
                             List<String> documents,
                             List<Map<String, Object>> metadatas,
                             boolean forceReEmbed,
                             List<String> deleteKeys) {
        upsertChunksInternal(tenant, collection, ids, documents, metadatas, null, null, forceReEmbed,
                deleteKeys, null);
    }

    /**
     * Same-model vector PASSTHROUGH (nexus-hxry2, RDR-166): store caller-supplied
     * embeddings VERBATIM, skipping the server-side embedder.
     *
     * <p>The migration uses this when the source collection's embedding model
     * equals the target's wired model: the stored Chroma vectors were produced by
     * exactly the model the target collection is searched against, so re-embedding
     * would only re-bill the operator's Voyage key for identical vectors. Each
     * vector's dimension MUST match the dispatched {@code chunks_<dim>} table — a
     * mismatch fails loud (the contamination guard; never a silent embed fallback).
     * No embedder is invoked, so the token count is always 0.
     *
     * @param embeddings one vector per id (length must equal {@code ids})
     */
    public void upsertChunksWithVectors(String tenant, String collection,
                                        List<String> ids,
                                        List<String> documents,
                                        List<float[]> embeddings,
                                        List<Map<String, Object>> metadatas) {
        upsertChunksWithVectors(tenant, collection, ids, documents, embeddings, metadatas, List.of());
    }

    /** {@code deleteKeys}-aware sibling of {@link #upsertChunksWithVectors} — see {@link #upsertChunksWithTokens(String, String, List, List, List, boolean, List)}. */
    public void upsertChunksWithVectors(String tenant, String collection,
                                        List<String> ids,
                                        List<String> documents,
                                        List<float[]> embeddings,
                                        List<Map<String, Object>> metadatas,
                                        List<String> deleteKeys) {
        upsertChunksWithVectors(tenant, collection, ids, documents, embeddings, metadatas, deleteKeys, null);
    }

    /**
     * Ownership-guarded sibling of the passthrough write (RDR-223 Phase 3 Step 2, nexus-z0o2p.24):
     * see {@link #upsertChunksWithTokens(String, String, List, List, List, boolean, List,
     * OwnershipGuard)}. Supplied vectors do not exempt a chash from the check.
     */
    public void upsertChunksWithVectors(String tenant, String collection,
                                        List<String> ids,
                                        List<String> documents,
                                        List<float[]> embeddings,
                                        List<Map<String, Object>> metadatas,
                                        List<String> deleteKeys,
                                        OwnershipGuard guard) {
        // nexus-e0hd2 review F2: this is the server-to-server ingest path
        // (MigrationHandler /ingest-cloud) — ids arrive from an EXTERNAL
        // source with no HTTP-boundary validation. Validate here so a
        // malformed id fails loud with its index BEFORE the batch
        // transaction, not reason-poor at the chunks CHECK. RDR-180
        // (nexus-jxizy.7): ONE strict tier — the full-digest 64-hex is the
        // only accepted id shape (the byte[16]-era length-only tolerance is
        // retired; PgVectorServingContractTest pins the rejection).
        if (ids != null) {
            for (int i = 0; i < ids.size(); i++) {
                dev.nexus.service.db.Chash.requireCanonical(ids.get(i), "ids[" + i + "]");
            }
        }
        if (embeddings == null || embeddings.size() != ids.size()) {
            throw new IllegalArgumentException(
                "upsertChunksWithVectors requires one embedding per id: ids="
                + ids.size() + " embeddings=" + (embeddings == null ? "null" : embeddings.size()));
        }
        // forceReEmbed is irrelevant to the passthrough path: dedupProvided != null
        // gates the existence-partition check off unconditionally below, before
        // forceReEmbed is ever consulted. Pass false — never wire this true here,
        // it would be dead plumbing with no behavioral effect.
        upsertChunksInternal(tenant, collection, ids, documents, metadatas, null, embeddings, false,
                deleteKeys, guard);
    }

    /** Chashes per ownership-check query (well under the Bind-message parameter ceiling). */
    private static final int OWNERSHIP_CHECK_BATCH = 300;

    /**
     * Metadata keys a refusal / would-refuse log line carries for the first unowned chunk, to name
     * its writer. {@code source_path} and {@code title} ARE tenant content (a file path, a document
     * title): they are logged on purpose, 120 characters each, because "which writer is this" is
     * the question the line exists to answer and the operator reading the engine log is the party
     * that already holds the tenant's data (RDR-223 names them as the line's content). What is left
     * out is what that question does not need and what is most sensitive: no {@code source_uri} (a
     * full URL that can carry credentials or query strings) and no chunk text. A value that is itself
     * a URL loses its userinfo, query and fragment ({@link OwnerlessLogText#redactUrl}). The line's
     * retention is the deployment's log retention (docs/privacy-policy.md, "Engine logs").
     */
    private static final List<String> OWNERSHIP_LOG_META_KEYS = List.of("source_path", "title", "source_agent");

    /** Longest {@code User-Agent} / {@code X-Nexus-Client-Version} the log line carries (same bound as the metadata fields). */
    static final int OWNERSHIP_LOG_FIELD_MAX = 120;

    /** Longest collection name the log line carries; the collection is quoted and cleaned like a header. */
    static final int OWNERSHIP_LOG_COLLECTION_MAX = 256;

    /** Rate limit for the refusal / would-refuse WARN line: one per (route, tenant, collection) per minute. */
    private final OwnerlessLogLimiter ownerlessLogLimiter = OwnerlessLogLimiter.system();

    /** Drops the ownerless-write log windows of {@code tenant} (bead nexus-0bl77, the test-only tenant reset
     *  route); returns how many were removed. */
    public int evictOwnerlessLogTenant(String tenant) {
        return ownerlessLogLimiter.evictTenant(tenant);
    }

    /**
     * The chashes of {@code distinctHex} that have a LIVE manifest row in {@code collection}: a
     * {@code catalog_document_chunks} row whose document is not tombstoned, the same owner {@code
     * nexus.chunk_live_owners} reports, so "owned" is exactly live(c). Scoped to the tenant AND the
     * collection: a chash owned in another collection, or by another tenant, does not count. Runs on
     * {@code ctx}, so the caller picks the transaction.
     *
     * <p>{@code public} so a test can call it on a connection that bypasses row-level security: on
     * the service's own connections RLS also scopes the read to the tenant, which would hide a
     * dropped tenant predicate. Not part of the engine's surface; nothing in main calls it from
     * outside this class.
     */
    /**
     * (RDR-229 P3.5c, item 6) The manifest is matched by the collection's id once {@code gate3} holds; a label that resolves to no id
     * owns nothing. There is no default-gate overload: a caller passes the gate it holds ({@code Gate3.never()} in a test).
     */
    public static Set<String> liveOwnedChashes(DSLContext ctx, String tenant, String collection,
                                                List<String> distinctHex, Gate3 gate3) {
        Set<String> owned = new HashSet<>(distinctHex.size() * 2);
        for (int start = 0; start < distinctHex.size(); start += OWNERSHIP_CHECK_BATCH) {
            List<byte[]> batch = new ArrayList<>(OWNERSHIP_CHECK_BATCH);
            for (String hex : distinctHex.subList(start,
                    Math.min(start + OWNERSHIP_CHECK_BATCH, distinctHex.size()))) {
                batch.add(dev.nexus.service.db.Chash.fromHex(hex).toBytes());
            }
            owned.addAll(ctx.selectDistinct(ChashHex.hex(CATALOG_DOCUMENT_CHUNKS.CHASH))
                .from(CATALOG_DOCUMENT_CHUNKS)
                .join(CATALOG_DOCUMENTS)
                    .on(CATALOG_DOCUMENTS.TENANT_ID.eq(CATALOG_DOCUMENT_CHUNKS.TENANT_ID)
                        .and(CATALOG_DOCUMENTS.TUMBLER.eq(CATALOG_DOCUMENT_CHUNKS.DOC_ID)))
                .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(tenant)
                    .and(IdOnly.collectionIs(tenant, CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, collection))
                    .and(CATALOG_DOCUMENT_CHUNKS.CHASH.in(batch))
                    .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                .fetch(0, String.class));
        }
        return owned;
    }

    /**
     * RDR-223 Phase 3 Step 2 (nexus-z0o2p.24), first of two ownership checks: every chash in
     * {@code ids} must already have a live manifest row in {@code collection} (see {@link
     * #liveOwnedChashes}). Anything else is an ownerless write: this route would put a chunk in
     * the collection that no document owns, which is what {@code /v1/catalog/manifest/write_many}
     * and {@code /append} exist to prevent.
     *
     * <p>This one runs in its own short read transaction BEFORE embedding and before every branch
     * that could skip the embed or write first, so a refused request pays no embedder call and
     * changes no row (not even the metadata-only refresh the existence partition commits for a chunk
     * it already holds). It cannot be the only check: the embedder call must stay outside any
     * transaction (RDR-181), so a chash can lose its last owner between this read and the write, and
     * the post-commit sweep may then delete its chunk row, after which the write's {@code INSERT ...
     * ON CONFLICT} would create a NEW ownerless row. The write transaction therefore checks again
     * under the sweep gate (see {@link #recheckOwnershipInWriteTransaction}).
     *
     * <p>A supplied field naming a document or owner never satisfies the check: only a manifest
     * row does. Duplicate ids count once.
     *
     * @return true when chashes were unowned and log-only let the request proceed (so the in-transaction
     *         recheck does not count the same request twice)
     * @throws OwnerlessChunkWriteException under {@link OwnerlessWriteMode#ENFORCE} when any chash is unowned
     */
    private boolean checkOwnership(String tenant, String collection, List<String> ids,
                                   List<Map<String, Object>> metadatas, OwnershipGuard guard) {
        List<String> distinct = new ArrayList<>(new java.util.LinkedHashSet<>(ids));
        Set<String> owned = tenantScope.withTenant(tenant, ctx ->
            liveOwnedChashes(ctx, tenant, collection, distinct, gate3));
        List<String> unowned = new ArrayList<>();
        for (String hex : distinct) {
            if (!owned.contains(hex)) {
                unowned.add(hex);
            }
        }
        if (!unowned.isEmpty()) {
            reportUnowned(tenant, collection, ids, metadatas, distinct.size(), unowned, guard, "pre_embed");
            return true;   // only reached under log-only: enforce threw
        }
        return false;
    }

    /**
     * Second ownership check, INSIDE the write transaction, after the embed and under the shared
     * sweep gate ({@link CatalogRepository#acquireSweepGateShared}; the post-commit sweep takes it
     * EXCLUSIVE, so it cannot delete a chunk row between this read and the insert that follows in the
     * same transaction). Covers only the rows the insert will write: the chashes the existence
     * partition already settled were updated in place and create nothing.
     */
    private List<String> recheckOwnershipInWriteTransaction(DSLContext ctx, String tenant, String collection,
                                                            List<String> insertChashes, List<String> allIds,
                                                            List<Map<String, Object>> metadatas, OwnershipGuard guard) {
        CatalogRepository.acquireSweepGateShared(ctx, tenant, collection);
        List<String> distinct = new ArrayList<>(new java.util.LinkedHashSet<>(insertChashes));
        Set<String> owned = liveOwnedChashes(ctx, tenant, collection, distinct, gate3);
        List<String> unowned = new ArrayList<>();
        for (String hex : distinct) {
            if (!owned.contains(hex)) {
                unowned.add(hex);
            }
        }
        if (!unowned.isEmpty() && guard.mode() == OwnerlessWriteMode.ENFORCE) {
            // Counted and thrown here: the write must stop before the insert, and the refusal is not a
            // 40P01, so DeadlockRetry does not re-run it. One count per refused request.
            reportUnowned(tenant, collection, allIds, metadatas, distinct.size(), unowned, guard, "in_tx");
        }
        // Log-only: the caller reports, ONCE per request (nexus-wbfpw.66 round 2). This recheck runs
        // inside the write's DeadlockRetry lambda, so a 40P01 on the insert after it re-runs it, and
        // counting here counted a retried request once per attempt. RDR-223's soak reads the
        // would_refuse counter to decide the enforce flip.
        return unowned;
    }

    /**
     * A request header for the log line: "absent" when null or blank, else cleaned by {@link
     * OwnerlessLogText#quoted}: control characters and Unicode line separators collapsed to a space,
     * cut to {@link #OWNERSHIP_LOG_FIELD_MAX}, with {@code "} and a backslash neutralised. The caller
     * wraps the result in double quotes, so a header value cannot close the quote and append
     * {@code key=value} pairs of its own, or end the line.
     */
    private static String clipLogField(String value) {
        return OwnerlessLogText.quoted(value, OWNERSHIP_LOG_FIELD_MAX);
    }

    /**
     * Count, log (rate limited) and, under enforce, refuse a request that carries unowned chashes.
     * The log line names the writer: the request's {@code User-Agent} and {@code
     * X-Nexus-Client-Version} (absent = a client older than the cut that sends it) and the first
     * unowned chunk's {@code source_path}/{@code title}/{@code source_agent}. The counters count every
     * request; only the log line is limited.
     */
    private void reportUnowned(String tenant, String collection, List<String> ids,
                               List<Map<String, Object>> metadatas, int requested, List<String> unowned,
                               OwnershipGuard guard, String phase) {
        List<String> sample = unowned.subList(0, Math.min(8, unowned.size()));
        boolean enforce = guard.mode() == OwnerlessWriteMode.ENFORCE;
        if (enforce) {
            OwnerlessWriteActivity.recordRefused();
        } else {
            OwnerlessWriteActivity.recordWouldRefuse();
        }
        long suppressed = ownerlessLogLimiter.tryAcquire(guard.route() + "|" + tenant + "|" + collection);
        if (suppressed >= 0) {
            String writer = "";
            int firstIdx = ids.indexOf(unowned.get(0));
            if (metadatas != null && firstIdx >= 0 && firstIdx < metadatas.size()
                    && metadatas.get(firstIdx) != null) {
                Map<String, Object> meta = metadatas.get(firstIdx);
                StringBuilder sb = new StringBuilder();
                for (String key : OWNERSHIP_LOG_META_KEYS) {
                    Object v = meta.get(key);
                    if (v != null && !String.valueOf(v).isBlank()) {
                        // the bracket pair, ';' and '=' delimit first_chunk_meta: a value carries none of them
                        sb.append(key).append('=')
                          .append(OwnerlessLogText.metaValue(String.valueOf(v), OWNERSHIP_LOG_FIELD_MAX)).append(';');
                    }
                }
                writer = sb.toString();
            }
            String clientVersion = clipLogField(guard.clientVersion());
            String userAgent = clipLogField(guard.userAgent());
            log.warn("event={} route={} tenant={} collection=\"{}\" phase={} unowned={} requested={} sample={} "
                            + "user_agent=\"{}\" client_version=\"{}\" suppressed_since_last={} first_chunk_meta=[{}]",
                    enforce ? "ownerless_chunk_write_refused" : "ownerless_chunk_write_would_refuse",
                    guard.route(), tenant, OwnerlessLogText.quoted(collection, OWNERSHIP_LOG_COLLECTION_MAX),
                    phase, unowned.size(), requested,
                    String.join(",", sample), userAgent, clientVersion, suppressed, writer);
        }
        if (enforce) {
            throw new OwnerlessChunkWriteException(
                    guard.route(), collection, unowned.size(), requested, sample);
        }
    }

    private void upsertChunksInternal(String tenant, String collection,
                                      List<String> ids,
                                      List<String> documents,
                                      List<Map<String, Object>> metadatas,
                                      long[] tokensOut,
                                      List<float[]> providedEmbeddings,
                                      boolean forceReEmbed,
                                      List<String> deleteKeys,
                                      OwnershipGuard guard) {
        if (ids.isEmpty()) return;
        int dim = dimForCollection(tenant, collection);
        // RDR-225 (nexus-3wh8d.13): the collection's model is what every chunk row carries and what
        // routes it to its partition. A model with no partition is refused HERE, before the ownership
        // check, the embedder and every write statement, naming the model; the lookup is a cache hit
        // (dimForCollection just resolved the same row) and so is the partition answer after the first
        // write of a model.
        // nexus-mp8ys: a retired name (superseded_by set) is refused here, before the ownership check,
        // the embedder and every write, naming the successor; see CollectionSupersededException.
        final String embeddingModel = CollectionRegistry.lookupWritable(tenantScope, tenant, collection).embeddingModel();
        ModelPartitions.require(tenantScope, tenant, ModelPartitions.CHUNKS, embeddingModel);

        // RDR-223 Phase 3 Step 2 (nexus-z0o2p.24): the ownership check runs here, after the
        // collection resolved (an unregistered collection answers 'register it first' ahead of
        // this) and BEFORE the force_re_embed / supplied-vector / existence-partition branches and
        // BEFORE embedding, so a refused write never pays the embedder and no branch skips it.
        boolean ownershipReportedLogOnly = false;
        if (guard != null) {
            ownershipReportedLogOnly = checkOwnership(tenant, collection, ids, metadatas, guard);
        }
        final boolean recheckInTransaction = guard != null && !ownershipReportedLogOnly;

        // De-duplicate IDs (first-wins, matching T3Database._write_batch). Also required
        // for correctness: ON CONFLICT cannot affect the same row twice within one
        // statement's snapshot, and the batch shares a transaction.
        // Postgres text/jsonb cannot carry NUL (0x00) — Chroma and SQLite tolerated it,
        // so legacy PDF-extraction chunks arrive with NUL noise (bead nexus-rvfwj; 62 of
        // 5,233 production dt-papers chunks). Strip NULs from chunk text and metadata
        // string values before embed+bind; without this the whole batch dies with
        // "invalid byte sequence for encoding UTF8: 0x00". The chash is the caller's
        // identity and is never recomputed from the sanitized text — affected chashes
        // are logged so the sanitization delta stays auditable.
        List<String> dedupIds  = new ArrayList<>();
        List<String> dedupDocs = new ArrayList<>();
        List<Map<String, Object>> dedupMetas = new ArrayList<>();
        List<float[]> dedupProvided = providedEmbeddings != null ? new ArrayList<>() : null;
        List<String> nulSanitized = new ArrayList<>();
        Set<String> seen = new HashSet<>();
        for (int i = 0; i < ids.size(); i++) {
            if (seen.add(ids.get(i))) {
                String doc = documents.get(i);
                String clean = stripNul(doc);
                if (!clean.equals(doc)) {
                    nulSanitized.add(ids.get(i));
                }
                dedupIds.add(ids.get(i));
                dedupDocs.add(clean);
                dedupMetas.add(sanitizeNulDeep(metadatas.get(i)));
                if (dedupProvided != null) dedupProvided.add(providedEmbeddings.get(i));
            }
        }
        if (!nulSanitized.isEmpty()) {
            log.warn("event=upsert_nul_sanitized collection={} count={} chashes={}",
                    collection, nulSanitized.size(), String.join(",", nulSanitized));
        }
        int collapsed = ids.size() - dedupIds.size();
        if (collapsed > 0) {
            log.info("event=upsert_dedup_collapsed collection={} received={} kept={} collapsed={}",
                    collection, ids.size(), dedupIds.size(), collapsed);
        }

        // nexus-ps9wb: PgVector DEADLOCK (SQLState 40P01) fix. Two concurrent upsert
        // batches into the SAME collection that touch overlapping chashes in different
        // arrival orders lock the shared rows in opposite orders on the multi-row
        // INSERT ... ON CONFLICT below -> lock cycle -> Postgres kills a victim -> the
        // caller sees HTTP 500. Sorting the dedup'd rows by chash (the ON CONFLICT key)
        // gives EVERY batch one global lock-acquisition order, so no cycle can form.
        // Done BEFORE embedding so the computed embeddings inherit the sorted order (no
        // separate reorder of the possibly-immutable embeddings list). Mutated IN PLACE
        // (clear + re-add) so the list references stay effectively-final for the lambda
        // captures in the write transaction below.
        if (dedupIds.size() > 1) {
            Integer[] perm = new Integer[dedupIds.size()];
            for (int i = 0; i < perm.length; i++) perm[i] = i;
            Arrays.sort(perm, Comparator.comparing(dedupIds::get));
            List<String> oIds = new ArrayList<>(dedupIds);
            List<String> oDocs = new ArrayList<>(dedupDocs);
            List<Map<String, Object>> oMetas = new ArrayList<>(dedupMetas);
            List<float[]> oProvided = dedupProvided != null ? new ArrayList<>(dedupProvided) : null;
            dedupIds.clear();
            dedupDocs.clear();
            dedupMetas.clear();
            if (dedupProvided != null) dedupProvided.clear();
            for (int idx : perm) {
                dedupIds.add(oIds.get(idx));
                dedupDocs.add(oDocs.get(idx));
                dedupMetas.add(oMetas.get(idx));
                if (dedupProvided != null) dedupProvided.add(oProvided.get(idx));
            }
        }

        // RDR-181 (bead nexus-f0r8p.2): existence-partition — skip re-embedding
        // chunks whose vector is already stored for (tenant, collection, chash).
        // Only applies to the server-embed path: the passthrough path (dedupProvided
        // != null, upsertChunksWithVectors) already skips the embedder unconditionally
        // and writes caller-supplied vectors verbatim, so running the existence check
        // there would be pure overhead with no win.
        //
        // insertIdx: indices into dedupIds/dedupDocs/dedupMetas that will be embedded
        // (or, for passthrough, already carry a supplied vector) and written via the
        // INSERT ... ON CONFLICT below. A chash whose have-vector branch succeeds
        // (metadata-only UPDATE affected 1 row, inside resolveNeedEmbedIdx's single
        // short transaction) is FULLY handled there and excluded from insertIdx —
        // re-inserting it would be redundant: its vector is untouched, which is the
        // whole point of the optimization.
        NeedEmbedResolution resolution = null;
        if (dedupProvided == null && !dedupIds.isEmpty() && !forceReEmbed) {
            // RDR-181 (bead nexus-f0r8p.3): forceReEmbed bypasses the existence
            // check entirely — the rare model-drift-within-collection recompute,
            // and the escape for the (0%-hit) first-index path so it never pays
            // for the existence SELECT with no offsetting benefit.
            resolution = resolveNeedEmbedIdx(tenant, collection, dim, dedupIds, dedupDocs, dedupMetas,
                    deleteKeys);
        }
        List<Integer> insertIdx = resolution != null ? resolution.needEmbedIdx() : null;
        // RDR-222 Phase 0 (bead nexus-ulrjq): the original-absentee subset feeds the
        // raced-embed count below. No partition ran (passthrough/forceReEmbed/empty
        // batch) or it failed fail-safe — either way there is no absentee/present
        // distinction to measure, so raced-embed counting is simply skipped for this
        // call (empty set), never guessed at.
        Set<Integer> originalAbsentIdx = resolution != null ? resolution.originalAbsentIdx() : Set.of();
        if (insertIdx == null) {
            // Passthrough, forceReEmbed, an empty batch, or the existence-check
            // transaction itself failing (fail-safe: a SELECT/UPDATE error must never
            // be read as "everything already has a vector", which would silently skip
            // embedding a genuinely new chunk) — every row is embedded/written,
            // exactly as today.
            insertIdx = new ArrayList<>(dedupIds.size());
            for (int i = 0; i < dedupIds.size(); i++) insertIdx.add(i);
        }
        // Test-only interleaving seam (RDR-222 Phase 0 fix round) — see
        // afterNeedEmbedResolvedHookForTests javadoc. Fires AFTER insertIdx/
        // originalAbsentIdx are finalized and BEFORE embedding. No-op in production.
        Runnable needEmbedResolvedHook = afterNeedEmbedResolvedHookForTests;
        if (needEmbedResolvedHook != null) {
            needEmbedResolvedHook.run();
        }
        List<String> docsToEmbed = new ArrayList<>(insertIdx.size());
        for (int idx : insertIdx) docsToEmbed.add(dedupDocs.get(idx));

        int embedSkipped = dedupIds.size() - insertIdx.size();
        if (embedSkipped > 0) {
            log.info("event=upsert_embed_skipped collection={} skipped={} embedded={}",
                    collection, embedSkipped, insertIdx.size());
        }

        // Embeddings: either caller-supplied (same-model PASSTHROUGH, nexus-hxry2)
        // or computed server-side (the default Seam B path), for exactly the
        // insertIdx subset. When the caller supplies vectors we skip the embedder
        // entirely — no Voyage call, token count stays 0 — because the source model
        // equals the target's wired model (validated client-side) and re-embedding
        // would re-bill for identical vectors. Collection-aware routing when wired
        // with the router (production / Seam B path), identical to the Chroma
        // VectorRepository flow. Uses *WithUsage to capture the token count (bead
        // nexus-ehc4q), surfaced to VectorHandler via the Tokened<T> return value
        // (not a ThreadLocal). embed() runs OUTSIDE any transaction (RDR-181
        // Technical Design) — resolveNeedEmbedIdx's existence-check transaction
        // above has already committed by the time we get here, and the DeadlockRetry-
        // wrapped INSERT below has not yet started; never wrap this call in either.
        List<float[]> embeddings;
        if (dedupProvided != null) {
            embeddings = dedupProvided;  // passthrough — no embed, tokensOut stays 0
        } else if (docsToEmbed.isEmpty()) {
            // RDR-181: every chash in this batch was settled by the have-vector
            // metadata-only UPDATE above — skip the embedder round-trip entirely
            // rather than invoking it with an empty batch (the whole point of this
            // bead: a batch of pure metadata refreshes bills Voyage for nothing).
            embeddings = List.of();
        } else {
            EmbedResult embedResult = (docRouter != null)
                    ? docRouter.embedForCollectionWithUsage(tenantScope, tenant, collection, docsToEmbed)
                    : docEmbedder.embedWithUsage(docsToEmbed);
            if (tokensOut != null) tokensOut[0] = embedResult.tokens();
            embeddings = embedResult.embeddings();
        }

        // Fail loud BEFORE any SQL if a vector's dimension does not match the
        // dispatched table dimension (no truncation, no padding). For the
        // passthrough path this is ALSO the contamination guard: a supplied vector
        // whose dim disagrees with the target table is rejected, never stored.
        for (float[] vec : embeddings) {
            if (vec.length != dim) {
                throw new IllegalArgumentException(
                    "embedder produced a " + vec.length + "-dim vector for collection '"
                    + collection + "' which dispatches to embedding_" + dim);
            }
        }

        String table = chunksTable(dim);

        // RDR-204 Phase 1 (bead nexus-ft04v.7): require catalog_collections to already carry a row for `collection` before any
        // chunk write; never add a chunk write path that bypasses this check. It is checked INSIDE the batch transaction below,
        // as that lambda's first statement (CollectionRegistry.requireWritable on the write's own ctx): after the embed round trip,
        // in the gap a supersede can commit in (nexus-i15oc; a retired row is refused, a cache hit is always a live row, so the
        // common case stays free), and, for a request that named the collection by id, as the by-id read FOR KEY SHARE that keeps
        // the id from being freed and its label taken again under the write (RDR-229 P3.5a, ExpectedCollectionIds).

        // nexus-ps9wb belt-and-suspenders: the chash sort above removes the
        // same-collection lock cycle, but a residual deadlock is still possible
        // against a concurrent writer on a DIFFERENT lock order (e.g. a concurrent
        // delete, or the catalog_collections registration path). The deadlock victim's
        // transaction is ALREADY rolled back by Postgres, so re-running the batch is
        // safe (idempotent ON CONFLICT upsert). Bounded retries with jitter; on
        // exhaustion the original exception propagates unchanged.
        // nexus-ps9wb belt: the chash sort above removes the same-collection lock
        // cycle, but a residual deadlock is still possible against a concurrent writer
        // on a DIFFERENT lock order (e.g. a concurrent delete). The victim's txn is
        // already rolled back, so re-running the idempotent ON CONFLICT batch is safe.
        // Embeddings were computed ABOVE, outside this retry, so a retry never re-bills
        // Voyage. Shared helper — same belt guards every multi-row upsert path.
        // Effectively-final copy for the lambda captures below: insertIdx is assigned
        // via one of two branches above (the existence-partition result or the
        // identity fallback), so javac sees more than one assignment statement and
        // refuses to treat it as effectively final even though exactly one runs.
        final List<Integer> finalInsertIdx = insertIdx;
        // RDR-222 Phase 0 (bead nexus-ulrjq): the chashes (not indices — finalInsertIdx's
        // index space is dedupIds', which the RETURNING rows below cannot be matched
        // against positionally without assuming Postgres preserves multi-row VALUES
        // order, an implementation detail this does not rely on) that were ORIGINAL
        // absentees per resolveNeedEmbedIdx's partition — see NeedEmbedResolution.
        final Set<String> finalOriginalAbsentChashes = new HashSet<>();
        for (int idx : originalAbsentIdx) {
            finalOriginalAbsentChashes.add(dedupIds.get(idx));
        }
        // RDR-181 (bead nexus-f0r8p.2): when the existence-partition resolved every
        // chash via the have-vector metadata-only UPDATE (a pure re-index-with-no-
        // content-change batch), finalInsertIdx is empty and there is NOTHING left to
        // insert — skip this transaction's connection acquisition entirely rather
        // than borrowing a pool connection just to run a no-op INSERT ... ON CONFLICT
        // over zero rows. Under concurrent load with a bounded HikariCP pool (see
        // ChashVectorConcurrencyTest), an unconditional extra checkout per call is
        // real, avoidable contention.
        if (!finalInsertIdx.isEmpty()) {
            // RDR-222 Phase 0: read/reset OUTSIDE the retry lambda so a value survives
            // DeadlockRetry.run's return, but explicitly zeroed at the TOP of each
            // attempt below — a retried attempt re-runs the INSERT from scratch (the
            // prior attempt's transaction is already rolled back by Postgres), so its
            // raced count must never accumulate onto a discarded attempt's count.
            final AtomicLong racedThisWrite = new AtomicLong();
            // RDR-222 Phase 0 fix round (bead nexus-ulrjq, critic #1): a bounded
            // sample of the raced chashes themselves, capped at 8 per event, so an
            // operator can join afterward against catalog_document_chunks and tell
            // a genuine cross-request retry race (single owner) apart from RDR-108
            // shared chunk text landing from independent callers (multiple owners)
            // — a decomposition aid, not a new counter. Same per-attempt reset
            // discipline as racedThisWrite: a fresh list every attempt, read only
            // after DeadlockRetry.run returns.
            final List<String>[] racedChashSampleHolder = new List[]{List.of()};
            final List<String> insertChashes = new ArrayList<>(finalInsertIdx.size());
            for (int idx : finalInsertIdx) insertChashes.add(dedupIds.get(idx));
            // Log-only in-transaction recheck result (nexus-wbfpw.66 round 2): the chashes the LAST
            // attempt found unowned, zeroed at the top of each attempt and reported once, below,
            // whether the write commits or finally fails. The recheck runs inside the retry lambda,
            // so reporting from inside it counted a 40P01-retried request once per attempt.
            final List<String>[] inTxUnownedHolder = new List[]{List.of()};
            try {
                RenameFollow.run(collection, gate -> DeadlockRetry.run(collection, () -> tenantScope.withTenant(tenant, ctx -> {
                    // advisory lock first (RenameGuard#runRename): the recheck below takes this same gate, and a gate wait behind
                    // a queued sweep while holding the registry key share could close a cycle with a verb that holds the gate.
                    // The gate is the label this attempt was GIVEN (RenameFollow): the row's current label, once a rename was seen.
                    // Taken whether or not the ownership recheck runs: the write is a manifest-class writer of the collection either way
                    CatalogRepository.acquireSweepGateShared(ctx, tenant, gate);
                    final CollectionRow registered = CollectionRegistry.requireWritable(ctx, tenant, collection);
                    // the id is the identity: the rows are written under the row's CURRENT label (see resolveNeedEmbedIdx). A rename that
                    // landed after the gate above is followed by running the attempt again from the top with the new label's gate first,
                    // never by taking that gate after this registry read (a gate-then-row inversion)
                    final String coll = registered.label();
                    RenameFollow.check(gate, registered);
                    racedThisWrite.set(0);
                    racedChashSampleHolder[0] = new ArrayList<>();
                    inTxUnownedHolder[0] = List.of();
                    // RDR-223 Phase 3 Step 2 (nexus-z0o2p.24): the second ownership check, in the
                    // write's own transaction, under the shared sweep gate, ahead of the insert.
                    if (recheckInTransaction) {
                        inTxUnownedHolder[0] = recheckOwnershipInWriteTransaction(
                                ctx, tenant, coll, insertChashes, ids, metadatas, guard);
                    }
                    // Bead nexus-h8rf6.2 (reduce per-request connection hold time): ONE
                    // multi-row INSERT ... ON CONFLICT instead of dedupIds.size() sequential
                    // round trips. The old per-row loop held this transaction's connection
                    // (and, transitively, the catalog_collections row lock any concurrent
                    // registration attempt for this collection was blocked on) open for N
                    // round trips — cheap on a near-zero-RTT localhost DB, but on a real
                    // network hop to Postgres every extra round trip is directly extra
                    // lock-hold time for every OTHER concurrent writer to this collection.
                    // Mirrors ChashRepository.upsertMany / doImportBatch, which already
                    // batch this way. Same ON CONFLICT semantics, same bound values, just
                    // one statement.
                    // nexus-xtmtf: chained .values() keeps this ONE multi-row
                    // statement (the h8rf6.2 lock-hold rationale); float[] (VectorBinding) +
                    // JSONB typed binds retire the ?::vector / ?::jsonb casts.
                    // RDR-181 (bead nexus-f0r8p.2): only insertIdx rows land here — chashes
                    // whose have-vector branch already succeeded via a metadata-only UPDATE
                    // are excluded (see insertIdx construction above); embeddings is aligned
                    // to insertIdx (position k), NOT to dedupIds (position idx) — the two
                    // lists diverge whenever the existence-partition skipped any embeds, so
                    // embeddings.get(idx) would silently pair the wrong vector with a chash.
                    DimTables.ChunkTable ch = DimTables.CHUNKS.get(dim);
                    // RDR-229 P3.1 stage 2b (nexus-p2m1x.17): the collection's registry id, read in THIS transaction
                    // (never cached: a rename or a re-registration gives the name a new id), set beside the name on
                    // every row and on the conflict arm. chunks carries CHECK (collection_id IS NOT NULL) NOT VALID,
                    // so a row without it is refused (23514); the conflict arm also stamps a chunk the stamp has not
                    // reached, whose update the CHECK would otherwise refuse. An unregistered name refuses here, 422.
                    final Long collectionId = registered.collectionId();
                    // RDR-229 P4.1 A3b (nexus-p2m1x.35): the row is written by its id; the name column, while it exists, is filled from the
                    // registry by the W-B trigger (vectors-090-1), and from P4.1 step 2 there is no such column to name
                    var insert = ctx.insertInto(ch.table())
                        .columns(ch.tenantId(), ch.chash(), ch.embeddingModel(),
                                 ch.chunkText(), ch.embedding(), ch.metadata(), CHUNKS.COLLECTION_ID);
                    for (int k = 0; k < finalInsertIdx.size(); k++) {
                        int idx = finalInsertIdx.get(k);
                        insert = insert.values(tenant, dedupIds.get(idx), embeddingModel,
                                dedupDocs.get(idx),
                                Vector.of(embeddings.get(k)),
                                JSONB.jsonb(toJson(dedupMetas.get(idx))),
                                collectionId);
                    }
                    // RDR-225: the four-column primary key (the partition keys are part of it).
                    // RDR-229 P3.5c (nexus-p2m1x.25), item 6: the name key arbitrates until gate 3 holds on the install, the id key
                    // (tenant_id, collection_id, chash, embedding_model: P3.3c's parent UNIQUE) from then on; Gate3 is read here, per
                    // attempt, never cached. RDR-229 #7 (nexus-p2m1x.20): either arbiter leaves the other unique key to trip on a
                    // racing insert, so the statement retries once (TwinKeyUpsert). Neither arm writes the name: a new row takes it from
                    // the W-B trigger, and a conflicting row keeps the name it has (P4.1 A3b; the id arm used to set the writer's label).
                    // The name arbiter is reachable only while gate 3 has not latched, and P4.1's drop needs the latch, so the column exists then.
                    final boolean byId = gate3.holds();
                    final var finalInsert = insert;
                    dev.nexus.service.db.TwinKeyUpsert.run(ctx, "chunks",
                        byId ? dev.nexus.service.db.TwinKeyUpsert.Arbiter.ID_KEY : dev.nexus.service.db.TwinKeyUpsert.Arbiter.NAME_KEY, c -> {
                    var upsert = (byId ? finalInsert.onConflict(ch.tenantId(), ch.collectionId(), ch.chash(), ch.embeddingModel())
                          : finalInsert.onConflict(ch.tenantId(), CHUNK_NAME_KEY_COLUMN, ch.chash(), ch.embeddingModel()))
                          .doUpdate()
                          .set(ch.chunkText(), DSL.excluded(ch.chunkText()))
                          .set(ch.embedding(), DSL.excluded(ch.embedding()))
                          .set(CHUNKS.COLLECTION_ID, DSL.excluded(CHUNKS.COLLECTION_ID))
                          // nexus-w94eo: MERGES metadata (mergeMetadata: current || incoming)
                          // rather than replacing it wholesale. This is the fix for the
                          // diagnosed late-commit revert — a 504'd upsert-chunks attempt the
                          // client had already given up on used to be able to land AFTER a
                          // later write (e.g. the streaming post-pass's enrichment) and wipe
                          // its keys back to this (older) attempt's payload. The request's
                          // delete_keys (nexus-y8xjh) strips named keys from the stored row
                          // first: a full-rewrite writer whose normalize step drops a sparse
                          // key as empty (quality_gate_overridden=False) names it there, or a
                          // stale True from an earlier write would outlive the rewrite.
                          .set(ch.metadata(),  mergeMetadata(ch.metadata(), DSL.excluded(ch.metadata()),
                                  deleteKeys))
                          // RDR-169 Phase B (bead nexus-zw2em): this ordinary content path
                          // always writes real chunk_text, so any pre-existing row it
                          // conflicts on ends up with retention='full' regardless of what it
                          // held before — closes the "reference-only row silently promoted to
                          // full content while retention stays stale" gap (retention is
                          // otherwise untouched by this DO UPDATE). Fresh INSERTs already get
                          // 'full' for free (the column DEFAULT, since retention is absent
                          // from this statement's column list); this only needs stating for
                          // the conflict branch.
                          .set(ch.retention(), "full")
                          // nexus-wbfpw.43: a client re-write of an existing chunk restarts
                          // reapable(c)'s grace window. created_at is write-once, so without
                          // this a re-indexed old chunk looks old to the reaper, which can
                          // delete it between this write and the manifest write. A fresh
                          // INSERT takes the column DEFAULT now(), so only the conflict
                          // branch needs stating.
                          .set(ch.lastWrittenAt(), DimTables.lastWrittenNow())
                          // RDR-222 Phase 0 (bead nexus-ulrjq, M-a): "this row was genuinely
                          // INSERTed, not reached via the ON CONFLICT DO UPDATE branch". The usual
                          // (xmax = 0) idiom is refused on a partitioned table (RDR-225, nexus-3wh8d.13:
                          // "cannot retrieve a system column in this context"), so
                          // DimTables#insertedByThisStatement reads the write-once created_at instead
                          // (a typed field comparison, not a raw SQL string, so RawSqlGateTest needs no
                          // SANCTIONED_STATEMENTS entry).
                          ;
                    return upsert.returningResult(ch.chash(), DSL.field(DimTables.insertedByThisStatement(ch)))
                          .fetch(); })
                          .forEach(r -> {
                              if (!Boolean.TRUE.equals(r.value2())
                                      && finalOriginalAbsentChashes.contains(r.value1())) {
                                  racedThisWrite.incrementAndGet();
                                  if (racedChashSampleHolder[0].size() < 8) {
                                      racedChashSampleHolder[0].add(r.value1());
                                  }
                              }
                          });
                    return null;
                })));
            } finally {
                // Log-only would_refuse, once per request: after the commit, or after the last attempt
                // failed. Enforce never gets here with a list (it threw inside the attempt and counted
                // there). An attempt that died before its recheck finished leaves the zeroed holder.
                if (recheckInTransaction && !inTxUnownedHolder[0].isEmpty()) {
                    reportUnowned(tenant, collection, ids, metadatas,
                            new java.util.LinkedHashSet<>(insertChashes).size(), inTxUnownedHolder[0],
                            guard, "in_tx");
                }
            }
            long raced = racedThisWrite.get();
            if (raced > 0) {
                // RDR-222 Phase 0: another writer committed one of THIS request's
                // originally-absent chashes between the existence partition and this
                // INSERT — this request paid a duplicate embed for it (RDR-181's
                // existence-check-then-embed window, M-b).
                log.info("event=upsert_embed_raced collection={} raced={} embedded={} raced_chashes={}",
                        collection, raced, finalInsertIdx.size(), String.join(",", racedChashSampleHolder[0]));
                RacedEmbedActivity.record(raced);
            }
        }
        log.debug("event=upsert_chunks_done collection={} table={} count={} embedded={} metadata_only={}",
                collection, table, dedupIds.size(), insertIdx.size(), embedSkipped);
    }

    // -------------------------------------------------------------------------
    // RDR-169 G4 reference-only rows: the engine has NO writer for them (RDR-223 Phase 3,
    // nexus-z0o2p.36). POST /v1/vectors/upsert-reference-only is RETIRED (410) and the
    // repository method behind it, with its SQL builder and write gate, was deleted: a
    // chunk with no manifest row is the ownerless write this phase refuses, and nothing in
    // production called it. The read path still serves rows that already carry
    // retention='reference-only' (NULL chunk_text); tests build such rows with
    // PgContainerHelper#insertReferenceOnlyChunk. A future writer must go through the
    // combined routes, so the row gets its manifest row in the same transaction.
    // -------------------------------------------------------------------------

    /**
     * Semantic search: embed the query server-side, then
     * {@code ORDER BY embedding <=> $q} with the tenant RLS scope, an optional metadata
     * {@code where} predicate, and {@code collection IN (...)} for multi-collection.
     *
     * <p>All collections in one call must share a dimension (they share the query
     * embedder); mixing dims is a caller error and fails loud.
     *
     * @param tenant          tenant principal for RLS scoping
     * @param queryText       search query (embedded server-side)
     * @param collectionNames collection names to search (filtered union, single query)
     * @param nResults        maximum rows returned
     * @param where           optional metadata equality predicates (ANDed); null/empty = none
     * @return flat result rows sorted by cosine distance ascending; each row carries
     *         {@code id}, {@code content}, {@code distance}, {@code collection}, plus the
     *         chunk's metadata keys flattened in (same shape as the Chroma path's
     *         flattened rows so handlers port unchanged)
     */
    /** Delegates to {@link #searchWithTokens}; discards the token count. source_uri not included. */
    public List<Map<String, Object>> search(String tenant, String queryText,
                                            List<String> collectionNames,
                                            int nResults,
                                            Map<String, Object> where) {
        return searchWithTokens(tenant, queryText, collectionNames, nResults, where, false).value();
    }

    /**
     * Backward-compat 5-arg overload of {@link #searchWithTokens} (source_uri not included).
     * Existing callers (contract tests, graph-hop, metadata-scoped) use this form.
     */
    public Tokened<List<Map<String, Object>>> searchWithTokens(String tenant, String queryText,
                                                               List<String> collectionNames,
                                                               int nResults,
                                                               Map<String, Object> where) {
        return searchWithTokens(tenant, queryText, collectionNames, nResults, where, false);
    }

    /**
     * Token-aware sibling of {@link #search} (bead nexus-ehc4q).
     * Returns search results alongside the embedding token count.
     *
     * <p><strong>RDR-191 Phase 4 (nexus-o8dil.16, F13 hazard).</strong> The distance
     * projection names {@code embedding_<dim>} explicitly via
     * {@link DimTables#embeddingColumn(int)} rather than a bare {@code embedding}
     * column - {@code nexus.chunks} carries three nullable embedding columns (one
     * non-null per row, DB CHECK-enforced) since the chunks_384/768/1024 unification,
     * so a bare {@code embedding} no longer resolves at all. Naming the WRONG dim's
     * column would still parse (all three exist on the table) but silently seq-scan
     * instead of using that dim's FULL HNSW index (F13: measured ~250x, deployment-
     * dependent on which dim is adopted) - see {@code PgVectorRepositoryRawSqlPlanShapeTest}
     * for the EXPLAIN-based proof that the guarded shape below (next paragraph) still
     * binds to the full index.
     *
     * <p><strong>DECISION (nexus-74zvm, F13 NULL-distance residual — GUARD chosen).</strong>
     * A foreign-dim row (mixed-dim collection; see {@link #dimForCollection}'s DECISION
     * for the general dim-scoping contract) has a NULL {@code embedding_<dim>} value, so
     * its computed distance is NULL; Postgres' default {@code NULLS LAST} means it sorts
     * after every real match and could still be emitted under {@code LIMIT} once live
     * (same-dim) matches run out — a distance-null search result, wrong regardless of
     * which plan the planner happened to pick. The WHERE clause below now adds
     * {@code embedding_<dim> IS NOT NULL}. This does not defeat the FULL
     * {@code idx_chunks_embedding_<dim>} bind above: pgvector's HNSW index structurally
     * never contains a NULL-valued row (there is no vector to place in the graph), so the
     * predicate is redundant AT THE INDEX and free — verified, not assumed, by
     * {@code PgVectorRepositoryRawSqlPlanShapeTest}'s guarded-shape EXPLAIN proof, and by
     * that suite's companion behavioral test that a foreign-dim row is never returned.
     *
     * @param includeSourceUri when true, resolves source_uri via catalog JOIN (opt-in, RDR-169 G5)
     */
    public Tokened<List<Map<String, Object>>> searchWithTokens(String tenant, String queryText,
                                                               List<String> collectionNames,
                                                               int nResults,
                                                               Map<String, Object> where,
                                                               boolean includeSourceUri) {
        return searchWithTokens(tenant, queryText, collectionNames, nResults, where, includeSourceUri, null);
    }

    /**
     * {@link #searchWithTokens} restricted to an allow-list of chunk hashes (nexus-jypmj, RDR-232 {@code chash_allow}).
     *
     * <p>{@code chashAllow == null} is the plain search, byte for byte. Non-null restricts the candidates to rows
     * whose chash is in the set (within the requested collections and the tenant's RLS) and ranks them EXACTLY:
     * the statement is {@code text_gated_search_by_chash_<dim>} (the exact rank over a chash set) run with index
     * scans off, so the HNSW index is not an option for the planner and a filtered search cannot lose recall. An
     * empty set returns no rows without embedding the query. See {@link #chashAllowedSearchFn}.
     *
     * @param chashAllow the allowed chashes as 32-byte values, de-duplicated by the caller; {@code null} = no restriction
     */
    public Tokened<List<Map<String, Object>>> searchWithTokens(String tenant, String queryText,
                                                               List<String> collectionNames,
                                                               int nResults,
                                                               Map<String, Object> where,
                                                               boolean includeSourceUri,
                                                               byte[][] chashAllow) {
        return searchWithTokens(tenant, queryText, collectionNames, nResults, where, includeSourceUri, chashAllow,
                                false);
    }

    /**
     * {@link #searchWithTokens} with {@code sensitivity=exclude} (nexus-rfvyy.7.3, RDR-243): when {@code
     * excludeSensitive} is true a chunk with any live sensitive owner is dropped INSIDE the search statement (the
     * functions' {@code p_exclude_sensitive}), so the page is filled to k from the rows that remain, never cut down
     * after the search. {@code false} is the search as it was; every row carries {@code sensitive} either way.
     */
    public Tokened<List<Map<String, Object>>> searchWithTokens(String tenant, String queryText,
                                                               List<String> collectionNames,
                                                               int nResults,
                                                               Map<String, Object> where,
                                                               boolean includeSourceUri,
                                                               byte[][] chashAllow,
                                                               boolean excludeSensitive) {
        if (chashAllow != null && chashAllow.length == 0) {
            return new Tokened<>(List.of(), 0L);
        }
        // RDR-270: the partition's one decision line is written however the search ends.
        return SearchPartitionDecision.around(decision -> {
            // nexus-tko2w: section_title / section_type / page_number are answered per manifest occurrence.
            var labelSplit = ManifestLabelStage.split(where);
            if (!labelSplit.active()) {
                return searchWithTokensUnlabelled(tenant, queryText, collectionNames, nResults, where, includeSourceUri,
                                                  false, null, chashAllow, excludeSensitive, decision);
            }
            // nexus-p89h4: the positive part of the predicate also runs inside the search, so a rare label is found.
            var wide = searchWithTokensUnlabelled(tenant, queryText, collectionNames,
                                                  ManifestLabelStage.widen(nResults), labelSplit.rest(), includeSourceUri,
                                                  true, ManifestPushdown.of(labelSplit.labels()), chashAllow,
                                                  excludeSensitive, decision);
            return new Tokened<>(labelStage().apply(tenant, wide.value(), labelSplit.labels(), nResults),
                                 wide.tokens(), wide.skippedCollections(), wide.queryVector());
        });
    }

    /** nexus-tko2w: stateless; answers the section_title / section_type / page_number where-keys from the manifest. */
    private ManifestLabelStage labelStage() {
        return new ManifestLabelStage(tenantScope, gate3);
    }

    /** {@link #searchWithTokens} for a {@code where} that carries none of the manifest-answered label keys. */
    private Tokened<List<Map<String, Object>>> searchWithTokensUnlabelled(String tenant, String queryText,
                                                                          List<String> collectionNames,
                                                                          int nResults,
                                                                          Map<String, Object> where,
                                                                          boolean includeSourceUri,
                                                                          boolean labelStageFollows,
                                                                          ManifestPushdown.Plan manifest,
                                                                          byte[][] chashAllow,
                                                                          boolean excludeSensitive,
                                                                          SearchPartitionDecision decision) {
        if (collectionNames == null || collectionNames.isEmpty()) {
            return new Tokened<>(List.of(), 0L);
        }
        // RDR-204 Phase 2 fix round (nexus-ft04v.16 fix round, C1): drop any
        // unregistered name before the dim check rather than aborting the whole
        // fan-out — see registeredSurvivors' own javadoc.
        List<String> skippedCollections = new ArrayList<>();
        collectionNames = registeredSurvivors(tenant, collectionNames, "searchWithTokens", skippedCollections);
        // RDR-227: the same name twice is one collection. The single-collection rule counts distinct names, and
        // the statement's collection = ANY(...) selects the same rows either way.
        collectionNames = new ArrayList<>(new java.util.LinkedHashSet<>(collectionNames));
        int dim = dimForCollection(tenant, collectionNames.get(0));
        for (String col : collectionNames) {
            int colDim = dimForCollection(tenant, col);
            if (colDim != dim) {
                throw new IllegalArgumentException(
                    "mixed dimensions in one search call: '" + collectionNames.get(0)
                    + "' is " + dim + "-dim but '" + col + "' is " + colDim
                    + "-dim - one query vector cannot serve both spaces");
            }
        }
        // RDR-225: the statement reads ONE model's partition, so the set must be one model (the client
        // already groups its calls by model; a registry that disagrees with a name is refused here, with
        // the wording the combined-query routes use).
        String model = requireHomogeneousModel(tenant, collectionNames);

        // Route by the first collection - the same-dim check above guarantees the set is
        // homogeneous, and the Python client never mixes embedder families in one call
        // (same convention as the Chroma path).
        EmbedResult embedResult = embedQuery(tenant, collectionNames.get(0), queryText, dim);
        Vector queryVec = Vector.of(embedResult.embeddings().get(0));
        WherePlan wherePlan = planWhere(where).withManifest(manifest).withExcludeSensitive(excludeSensitive);
        // RDR-229 P4.0 stage B: every name resolves to its registry id whatever the gate (the boot floor serves no search before gate 3
        // latches), and the statement is the <name>_by_id twin over all the ids; the router then asks for the id-predicate index.
        CollectionSelector sel = IdOnly.selector(tenantScope, tenant, collectionNames);

        org.jooq.Table<?> fn = chashAllow == null
            ? plainSearchFn(dim, queryVec, sel, wherePlan, nResults, model, tenant)
            : chashAllowedSearchFn(dim, queryVec, chashAllow, sel, wherePlan, nResults, model, tenant);

        // search-503: the HNSW walk and the exact re-run of an empty page share ONE bound (the budget hands the re-run
        // what the walk left), and a statement that hits it is the typed timeout, not a bare failure.
        final int boundMs = searchBoundMs();
        final var budget = new SearchStatementBudget(boundMs);
        final var phases = new ArmPhases();
        final boolean chashAllowed = chashAllow != null;
        final WherePlan manifestPlan = chashAllow == null && wherePlan.manifest() != null ? wherePlan : null;
        // RDR-270: the partition may take the search once the router has sent it to the walk (not for one collection or chash_allow).
        final var divert = chashAllow == null && collectionNames.size() > 1
            ? new PartitionedSearch.Divert(pciIndexes, model, tenant, sel, collectionNames, decision) : null;
        Result<? extends Record> result = SearchStatementTimeoutException.<Result<? extends Record>>mapping(
            tenant, nResults, boundMs, collectionNames,
            () -> phases.route + (budget.repairStarted() ? "+exact" : ""),
            () -> runPlainSearchStatement(tenant, model, fn, dim, sel, nResults, budget, true, phases, chashAllowed,
                                          manifestPlan, null, false, divert));

        List<Map<String, Object>> rows;
        QueryVector ringVector;
        if (result == null) {
            final Semaphore armGate = tenantScope.fanoutArmGate(fanoutArmPermits(System.getenv(FANOUT_ARM_PERMITS_ENV), tenantScope.poolSize()));
            var page = PartitionedSearch.run(tenant, nResults, collectionNames, divert.plan(), defaultFanoutParallelism(),
                RequestDeadlineProbe.currentDeadlineNanos(), defaultFanoutBudgetMs(), boundMs,
                (arm, route, run, requestDeadlineNanos, fanoutDeadlineNanos) -> runArm(tenant, model, arm.collection(),
                    sel.only(arm.collection()), dim, queryVec, wherePlan, nResults, requestDeadlineNanos, fanoutDeadlineNanos, boundMs,
                    armGate, run, null, route, divert.armIndexes()));
            rows = rowsOf(page);
            ringVector = new QueryVector(model, embedResult.embeddings().get(0), page.isEmpty() ? null : page.get(0).collection());
        } else {
            rows = plainSearchRows(result);
            // nexus-4lnn1.1.3: the vector for the recall canary's query ring. One collection: admitted to it. Several (one
            // model, one statement): to the collection of the nearest row; none when the statement returned no row.
            ringVector = collectionNames.size() == 1
                ? QueryVector.alone(model, embedResult.embeddings().get(0), collectionNames.get(0))
                : new QueryVector(model, embedResult.embeddings().get(0), nearestCollection(result));
        }
        // RDR-169 G5: surface address triple additively (chash + span always; source_uri opt-in)
        enrichSearchRows(tenant, rows, includeSourceUri, labelStageFollows, excludeSensitive);
        return new Tokened<>(rows, embedResult.tokens(), skippedCollections, ringVector);
    }

    /**
     * ONE {@code plain_search_<dim>} statement under the tenant RLS scope with the serving
     * GUCs. This is {@link #searchWithTokens}'s single-collection statement (moved, not changed) and
     * the body of every fan-out arm, plus the cardinality router (nexus-tu8wp.6): inside the same
     * transaction, a bounded count of the physical rows the selected collections hold decides whether
     * the statement runs exact or walks the shared HNSW index. See {@link #probeSelectedRows}.
     *
     * @param model the embedding model every selected collection shares (RDR-225): the router's probe counts
     *        this model's partition only, and {@code fn} was built with the same value
     * @param dim the dispatch dim {@code fn} was built for (names the chunks embedding column)
     * @param colls the collection names {@code fn} selects, the set the router's probe counts
     * @param statementTimeoutMs the statement bound, EVALUATED inside the transaction at the moment
     *        {@code statement_timeout} is set (after admission and the connection wait, so queueing
     *        is charged to the caller): the env-resolved search bound for {@link #searchWithTokens};
     *        {@code min(search bound, fan-out budget remaining, request budget remaining)} for a
     *        fan-out arm, which may throw there to refuse a statement whose budget is already spent
     * @param rebindBeforeExactRerun when true, {@code statementTimeoutMs} is evaluated again,
     *        immediately before the exact re-run, and its value bounds that re-run (the remaining
     *        budget shrinks while the first attempt runs); false keeps the first bound
     */
    private Result<? extends Record> runPlainSearchStatement(String tenant, String model, org.jooq.Table<?> fn,
                                                             int dim, CollectionSelector sel,
                                                             int nResults,
                                                             java.util.function.IntSupplier statementTimeoutMs,
                                                             boolean rebindBeforeExactRerun) {
        return runPlainSearchStatement(tenant, model, fn, dim, sel, nResults, statementTimeoutMs,
                                       rebindBeforeExactRerun, null, false, null);
    }

    /**
     * As above; {@code phases}, when not null, receives the setup, probe and statement timings.
     *
     * @param forceExact when true the cardinality router is bypassed and the statement runs the exact route
     *        (index scans off), whatever the collections hold: the {@code chash_allow} search, whose statement
     *        {@code fn} ranks a named set of rows and must not walk the HNSW index (nexus-jypmj)
     * @param manifestWhere non-null when {@code fn} is {@code manifest_search_<dim>} with a predicate (a label,
     *        title, content_type or catalog-meta filter inside the scan), the plan it was built from: a page the HNSW
     *        walk fills only in part is then re-run exact unless the manifest count shows it complete, see {@link
     *        #exactOnUnderReturn} (nexus-6pfgb.61, nexus-8ptg4)
     */
    private Result<? extends Record> runPlainSearchStatement(String tenant, String model, org.jooq.Table<?> fn,
                                                             int dim, CollectionSelector sel,
                                                             int nResults,
                                                             java.util.function.IntSupplier statementTimeoutMs,
                                                             boolean rebindBeforeExactRerun,
                                                             ArmPhases phases,
                                                             boolean forceExact,
                                                             WherePlan manifestWhere) {
        return runPlainSearchStatement(tenant, model, fn, dim, sel, nResults, statementTimeoutMs,
                                       rebindBeforeExactRerun, phases, forceExact, manifestWhere, null, false, null);
    }

    /**
     * As above; {@code canary}, when not null, is the recall canary's HNSW statement (nexus-4lnn1.1.4, RDR-230): the
     * statement, the settings batch and the router are the serving ones, and the canary's hook runs just before the
     * statement (a forced EXPLAIN of this very statement under this transaction's settings).
     * The plan check's sample is skipped, and the nexus-bq06h empty-page repair is not taken, so a walk that returns
     * nothing is read as nothing rather than as the exact answer.
     *
     * <p>RDR-270: {@code forceHnsw} skips the router probe and walks (a PCI arm; the walk is still wide when the arm-time check finds no
     * valid index). {@code divert}, when not null, is asked once the probe has sent the statement to the walk: true means the partition
     * runs instead, so the statement returns {@code null} unrun and its transaction closes; false lets it go on in this transaction.
     */
    private Result<? extends Record> runPlainSearchStatement(String tenant, String model, org.jooq.Table<?> fn,
                                                             int dim, CollectionSelector sel,
                                                             int nResults,
                                                             java.util.function.IntSupplier statementTimeoutMs,
                                                             boolean rebindBeforeExactRerun,
                                                             ArmPhases phases,
                                                             boolean forceExact,
                                                             WherePlan manifestWhere,
                                                             CanaryHook canary,
                                                             boolean forceHnsw,
                                                             java.util.function.BooleanSupplier divert) {
        return runPlainSearchStatement(tenant, model, fn, dim, sel, nResults, statementTimeoutMs, rebindBeforeExactRerun, phases,
                                       forceExact, manifestWhere, canary, forceHnsw, divert, pciIndexes);
    }

    /** As above over {@code pciIndexes}, the per-collection indexes the statement reads: a partition's arm reads the build-gated set (nexus-w47y6.19). */
    private Result<? extends Record> runPlainSearchStatement(String tenant, String model, org.jooq.Table<?> fn,
                                                             int dim, CollectionSelector sel,
                                                             int nResults,
                                                             java.util.function.IntSupplier statementTimeoutMs,
                                                             boolean rebindBeforeExactRerun,
                                                             ArmPhases phases,
                                                             boolean forceExact,
                                                             WherePlan manifestWhere,
                                                             CanaryHook canary,
                                                             boolean forceHnsw,
                                                             java.util.function.BooleanSupplier divert,
                                                             PciIndexSet pciIndexes) {
        final long setupStartNanos = System.nanoTime();
        // RDR-227 Step 1: a statement over exactly one collection that has no valid per-collection index walks
        // the shared leaf index, filtered down to that collection, and stops at the first rows the filter
        // admits. The widest ef_search is the cheap remedy that closes most of the gap, so such a statement
        // gets it. Decided here, before the transaction and so before the router probe; a statement the probe
        // then sends exact ignores ef_search. A statement over several collections cannot use a per-collection
        // index and keeps the serving value. The other HNSW sites (the dense gate, the by-id sites) do not
        // change.
        // RDR-229 P3.5c: from gate 3 the per-collection index is the id-predicate one (P3.4 builds it, the name family retires),
        // asked by the one resolved id. A selection that resolved no id has none.
        final String[] colls = sel.nameArray();
        final Long soleId = sel.byId() && colls.length == 1 ? sel.idOf(colls[0]) : null;
        final boolean indexed = colls.length == 1
            && (sel.byId() ? soleId != null && pciIndexes.hasValidIdIndex(model, tenant, soleId)
                           : pciIndexes.hasValidIndex(model, tenant, colls[0]));
        final boolean walkWide = colls.length == 1 && !indexed;
        // nexus-enew7: a collection whose index the REINDEX left red may carry an exact route (its anchor): exact up to its own bound.
        final int routeBound = colls.length != 1 ? 0 : PciExactRoute.maxRows(sel.byId()
            ? (soleId == null ? java.util.Optional.empty() : pciIndexes.anchorById(model, tenant, soleId))
            : pciIndexes.anchor(model, tenant, colls[0]));
        // The value the batch sets, as the setter returns it: the one the telemetry and the route label record
        // is the one Postgres was given, never a second computation of it.
        final int[] efSet = {-1};
        // nexus-wym0l: the tenant stamp and every serving setting below travel in ONE statement, applied by
        // withTenant before the work runs (and so before the router probe and the search, which depend on
        // them). They were seven round trips per arm. The pairing and the order of the settings are the ones
        // HnswServingGucParityTest pins; this block only changes how they reach Postgres.
        return tenantScope.withTenant(tenant, gucs -> {
            // nexus-g17tf: bound the statement so an orphaned or pathological scan cancels (57014) instead
            // of pinning xmin for hours. First, so the network bound set with it covers what follows
            // (nexus-u9zkn).
            PgSession.setSearchStatementTimeout(gucs, statementTimeoutMs.getAsInt());
            // Filtered-ANN recall: keep HNSW scanning past ef_search when the RLS +
            // collection + metadata predicates narrow the candidate set. SET LOCAL is
            // txn-scoped (same pool discipline as the TenantScope GUC stamp).
            gucs.set("hnsw.iterative_scan", "relaxed_order");
            // nexus-4ktfm: widen the traversal's candidate list too — iterative scan
            // cannot recover neighbors the ef-bounded traversal already pruned
            // (cross-tenant crowd-out; see PgSession.DEFAULT_EF_SEARCH_FLOOR).
            efSet[0] = walkWide ? PgSession.setHnswEfSearchWidest(gucs) : PgSession.setHnswEfSearch(gucs, nResults);
            // nexus-wbfpw.47: raise the iterative-scan budget so recall holds past 95% dead.
            PgSession.setHnswScanBudget(gucs);
            // nexus-6nkn3: a custom plan per execution so the planner sees the
            // collection set's selectivity (a cached generic HNSW plan on a tiny
            // collection ran ~30s and returned EMPTY in production).
            PgSession.setSearchPlanCacheMode(gucs);
        }, ctx -> {
            // nexus-tu8wp.6: the cardinality router. The threshold 0 disables it, and no probe runs.
            long startNanos = System.nanoTime();
            final int efSearch = efSet[0];
            if (phases != null) {
                phases.setupNanos = startNanos - setupStartNanos;
                phases.efSearch = efSearch;
            }
            int exactMaxRows = forceHnsw ? 0 : Math.max(PgSession.searchExactMaxRows(), routeBound);
            int probedRows = -1;
            boolean exact = false;
            boolean completed = false;
            boolean statementStarted = false;
            long statementStartNanos = 0L;
            try {
                Result<? extends Record> result;
                if (forceExact) {
                    exact = true;
                } else if (exactMaxRows > 0) {
                    probedRows = probeSelectedRows(ctx, dim, sel, model, tenant, exactMaxRows);
                    exact = probedRows <= exactMaxRows;
                    if (!exact && divert != null && divert.getAsBoolean()) {
                        completed = true;
                        return null;   // RDR-270: the partition runs, outside this transaction
                    }
                }
                statementStartNanos = System.nanoTime();
                statementStarted = true;
                if (phases != null) {
                    phases.probeNanos = statementStartNanos - startNanos;
                    phases.exact = exact;
                    phases.walkedWide = walkWide && !exact;
                    phases.probedRows = probedRows;
                }
                if (exact) {
                    // The selected set is small enough that the exact plan (PK-prefix bitmap scan or
                    // seq scan, then sort) is cheaper than an HNSW walk filtered down to it, and it is
                    // complete, so the empty-result fallback below has nothing to repair.
                    ROUTED_EXACT.incrementAndGet();
                    PgSession.disableIndexScanForExactFallback(ctx);
                    result = ctx.selectFrom(fn).fetch();
                } else {
                    ROUTED_HNSW.incrementAndGet();
                    if (indexed && canary == null) {
                        // RDR-227: a sampled arm (PciPlanCheck: the first arm of a new index, one per index per
                        // interval, one in DEFAULT_EVERY) asks the planner what it would do with this very
                        // statement, under this transaction's settings, and logs whether it chose the collection's
                        // own index. Never fails the arm. The statement is built only when the arm is sampled, and
                        // the sample's own time is taken out of the arm's statement time.
                        long sampleStart = System.nanoTime();
                        PciIndexSet.ValidIndex held = (sel.byId()
                                ? pciIndexes.validIdIndex(model, tenant, soleId)
                                : pciIndexes.validIndex(model, tenant, colls[0]))
                            .orElseGet(() -> new PciIndexSet.ValidIndex(sel.byId()
                                    ? PciCatalog.indexNameById(model, tenant, soleId)
                                    : PciCatalog.indexName(model, tenant, colls[0]),
                                java.time.Instant.EPOCH));
                        if (planCheck.sample(ctx, () -> ctx.selectFrom(fn), held, colls[0])) {
                            statementStartNanos += System.nanoTime() - sampleStart;
                        }
                    }
                    // nexus-zrcj7: plain_search_<dim> (vectors-009) replaces the raw
                    // rawVectorFetch(sql, binds) call — still wrapped by exactSelectFrom/
                    // exactOnUnderReturn for the nexus-bq06h exact fallback.
                    if (canary != null) {
                        canary.beforeStatement(ctx, () -> ctx.selectFrom(fn));
                        result = ctx.selectFrom(fn).fetch();
                    } else {
                        result = exactSelectFrom(ctx, nResults, fn, rebindBeforeExactRerun ? statementTimeoutMs : null,
                                                 manifestWhere != null, tenant, String.join(",", colls),
                                                 manifestWhere == null ? null
                                                     : manifestQualifying(ctx, sel, manifestWhere, model, tenant,
                                                                          true, null));
                    }
                }
                completed = true;
                return result;
            } finally {
                long endNanos = System.nanoTime();
                if (phases != null) {
                    // Stamped here so a statement that never returned (a 57014 timeout, an error) still shows
                    // the time it ran: the slow arms are the ones the fan-out telemetry exists to find. A probe
                    // that failed has no statement; its time is the probe's.
                    phases.completed = completed;
                    phases.route = slowRouteLabel(exactMaxRows, exact, probedRows, efSearch);
                    if (statementStarted) {
                        phases.statementNanos = endNanos - statementStartNanos;
                    } else {
                        phases.probeNanos = endNanos - startNanos;
                    }
                }
                logIfSlow(colls, slowRouteLabel(exactMaxRows, exact, probedRows, efSearch),
                          probedRows, endNanos - startNanos, completed);
            }
        });
    }

    /**
     * The cardinality router's probe (nexus-tu8wp.6): how many physical rows the selected collections
     * hold in this tenant, counted only up to {@code limit + 1}. Bounded at O(limit) on the primary
     * key's {@code (tenant, collection)} prefix however large the collections are. Runs inside the
     * search's own tenant transaction, so row-level security supplies the tenant predicate: another
     * tenant's rows in a same-named collection are not counted. It counts PHYSICAL rows (not the
     * live(c) subset the search returns), because that is the population the exact plan scans.
     *
     * <p>COUPLING: this WHERE clause must select the same rows as the {@code plain_search_<dim>} SQL
     * function's predicate: the model, the tenant and {@code collection = ANY(...)} (RDR-225). A predicate
     * added to one must be added to the other. An under-count here routes exact over a collection set far
     * larger than the threshold. The model and tenant predicates are what confine the count to ONE leaf of
     * the partitioned table, chosen when this statement is planned (the engine has set
     * {@code force_custom_plan} before it runs).
     *
     * <p>The manifest EXISTS of {@code manifest_search_<dim>} (nexus-p89h4) is deliberately NOT mirrored here: it
     * only narrows what the statement returns, so the probe's count stays the collection's, never an under-count.
     * A selective filter over a collection above the threshold therefore walks the HNSW index under
     * {@code hnsw.iterative_scan}, as every filter on the chunk row always did, and an empty page is repaired by
     * the nexus-bq06h exact re-run. A SHORT page that carries a manifest predicate is re-run exact too (nexus-6pfgb.61,
     * {@link #exactOnUnderReturn}).
     */
    private static int probeSelectedRows(DSLContext ctx, int dim, CollectionSelector sel, String model, String tenant,
                                         int limit) {
        Integer n = probeSelectedRowsQuery(ctx, dim, sel, model, tenant, limit).fetchOne(0, Integer.class);
        return n == null ? 0 : n;
    }

    /**
     * The probe's statement, apart from running it, so the plan pins and the count check in
     * {@code RouterProbeShapeIntegrationTest} read the plan of the statement the engine runs and not of a copy.
     *
     * <p>Shape. A leaf now holds one model, so a collection is a larger share of it than of the old single
     * per-tenant table (more than a quarter is expected). On a leaf that has been vacuumed the planner reads the
     * first {@code limit + 1} qualifying keys from the primary key's (tenant, collection) prefix as an Index Only
     * Scan at every share measured, up to 88 percent, with no change of shape. On a leaf that has been loaded and
     * analyzed but not vacuumed, so its visibility map is empty, the same statement takes a Seq Scan at 26
     * percent (measured; an ORDER BY on the collection does not help, it adds a Sort over the Seq Scan).
     * Autovacuum sets the map on a leaf after a bulk load (until then the router's probe is slower, not wrong).
     * The RDR-225 walk is one transaction and ends with ANALYZE only, so every leaf starts in that unvacuumed state;
     * the deploy runbook has the operator run VACUUM (ANALYZE) after boot, and {@code NX_SEARCH_EXACT_MAX_ROWS=0}
     * turns this probe off meanwhile. {@code RouterProbeShapeIntegrationTest} pins the VACUUMED case only.
     *
     * <p>Over a selection: {@code collection_id = ANY(ids)} always (RDR-229 P4.0 stage B). A selector built by name is resolved to ids here
     * ({@link IdOnly#selector}), so before the stamp moves have run it selects nothing and counts no row; a caller that must count unstamped rows
     * by their name column ({@link PciLeafCounting}'s pre-gate-3 count) builds its own statement. A selection that resolved no id counts no row.
     */
    static org.jooq.Select<? extends org.jooq.Record1<Integer>> probeSelectedRowsQuery(
            DSLContext ctx, int dim, CollectionSelector sel, String model, String tenant, int limit) {
        DimTables.ChunkTable ch = DimTables.CHUNKS.get(dim);
        // P4.0 stage B: the probe selects by id only; a selector built before the latch (name path) is resolved to ids here.
        final CollectionSelector byId = sel.byId() ? sel : IdOnly.selector(ctx, tenant, sel.names());
        org.jooq.Condition selected = byId.selectsNothing() ? DSL.falseCondition() : ch.collectionId().eq(DSL.any(byId.idArray()));
        return ctx.selectCount()
                  .from(ctx.selectOne()
                           .from(ch.table())
                           .where(ch.embeddingModel().eq(model))
                           .and(ch.tenantId().eq(tenant))
                           .and(selected)
                           // saturating: a bound of Integer.MAX_VALUE (a test seam, or an unvalidated source) must not wrap negative
                           .limit((int) Math.min((long) limit + 1, Integer.MAX_VALUE))
                           .asTable("probe"));
    }

    // -- the recall canary's statements (nexus-4lnn1.1.4, RDR-230) ---------------------------------------------------

    /**
     * What the canary's HNSW statement does inside its transaction, just before it runs: when asked, an EXPLAIN of this
     * very statement under the transaction's settings. The statement then runs on the same connection.
     */
    static final class CanaryHook {
        private final boolean explain;
        private final PciPlanCheck planCheck;
        private final String index;
        private final String collection;
        volatile String plan;

        CanaryHook(boolean explain, PciPlanCheck planCheck, String index, String collection) {
            this.explain = explain;
            this.planCheck = planCheck;
            this.index = index;
            this.collection = collection;
        }

        void beforeStatement(DSLContext ctx, java.util.function.Supplier<org.jooq.Select<?>> statement) {
            if (explain) {
                plan = planCheck.explainNow(ctx, statement.get(), index, collection);
            }
        }
    }

    /**
     * The recall canary's statements: the serving search statement for one collection, through
     * {@link #runPlainSearchStatement} (the settings batch, the router, the bound parameters, the tenant scope as
     * {@code nexus_svc}), each statement holding one search permit like a fan-out arm. See {@link PciCanary}.
     */
    PciCanary.Statements canaryStatements() {
        return canaryStatements(PciCanaryPolicy.PERMIT_WAIT, Gate3.never());
    }

    /** As above with the permit wait given (a test shortens it); an id target is refused while no latch is given. */
    PciCanary.Statements canaryStatements(java.time.Duration permitWait) {
        return canaryStatements(permitWait, Gate3.never());
    }

    /** As above for a canary that also measures id indexes: {@code latched} is the reconciler's (see {@link PciCanary.Target#selector}). */
    PciCanary.Statements canaryStatements(Gate3 latched) {
        return canaryStatements(PciCanaryPolicy.PERMIT_WAIT, latched);
    }

    PciCanary.Statements canaryStatements(java.time.Duration permitWait, Gate3 latched) {   // as above, the permit wait and the latch given
        return new PciCanary.Statements() {
            @Override
            public PciCanary.Leg hnsw(PciCanary.Target target, float[] query, int k, boolean explain) {
                return withCanaryPermit(permitWait, () -> {
                    CanaryHook hook = new CanaryHook(explain, planCheck, target.index(), target.collection());
                    ArmPhases phases = new ArmPhases();
                    Result<? extends Record> result = canaryStatement(target, query, k, false, phases, hook, latched);
                    return new PciCanary.Leg(canaryHits(result), hook.plan, phases.exact, phases.efSearch, phases.walkedWide);
                });
            }

            @Override
            public List<PciCanary.Hit> exact(PciCanary.Target target, float[] query, int k) {
                return withCanaryPermit(permitWait, () ->
                    canaryHits(canaryStatement(target, query, k, true, null, null, latched)));
            }
        };
    }

    private Result<? extends Record> canaryStatement(PciCanary.Target target, float[] query, int k, boolean exact,
                                                     ArmPhases phases, CanaryHook hook, Gate3 latched) {
        dev.nexus.service.db.CollectionRow entry = CollectionRegistry.lookup(tenantScope, target.tenant(), target.collection());
        if (!entry.embeddingModel().equals(target.model()) || entry.dimension() != query.length) {
            throw new IllegalStateException("the collection is no longer the one the index was built for");
        }
        CollectionSelector sel = target.selector(latched, tenantScope);   // the canary measures the index it was targeted at (PciCanary.Target)
        org.jooq.Table<?> fn = plainSearchFn(entry.dimension(), Vector.of(query), sel, planWhere(null), k,
            entry.embeddingModel(), target.tenant());
        return runPlainSearchStatement(target.tenant(), entry.embeddingModel(), fn, entry.dimension(), sel, k,
            PciCanaryPolicy.statementTimeoutMs(exact), false, phases, exact, null, hook, false, null);
    }

    private static List<PciCanary.Hit> canaryHits(Result<? extends Record> result) {
        List<PciCanary.Hit> hits = new ArrayList<>(result.size());
        for (Record rec : result) {
            hits.add(new PciCanary.Hit(rec.get("id", String.class), rec.get("distance", Double.class)));
        }
        return hits;
    }

    /** Run {@code work} holding one fan-out arm permit; refused when none frees within {@code wait}. */
    private <T> T withCanaryPermit(java.time.Duration wait, java.util.function.Supplier<T> work) {
        Semaphore gate = tenantScope.fanoutArmGate(
            fanoutArmPermits(System.getenv(FANOUT_ARM_PERMITS_ENV), tenantScope.poolSize()));
        try {
            if (!gate.tryAcquire(wait.toNanos(), TimeUnit.NANOSECONDS)) {
                throw new IllegalStateException("no search permit within " + wait.toMillis() + " ms");
            }
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException("interrupted awaiting a search permit", e);
        }
        try {
            return work.get();
        } finally {
            gate.release();
        }
    }

    /** Statements routed exact / left on HNSW by the cardinality router (nexus-tu8wp.6). */
    private static final java.util.concurrent.atomic.AtomicLong ROUTED_EXACT =
            new java.util.concurrent.atomic.AtomicLong();
    private static final java.util.concurrent.atomic.AtomicLong ROUTED_HNSW =
            new java.util.concurrent.atomic.AtomicLong();

    /** Package-visible for tests, same shape as {@link #exactFallbackCount()}. */
    public static long routedExactCount() {
        return ROUTED_EXACT.get();
    }

    /**
     * Plain-search statements that took the HNSW path: above the router threshold, or with the router
     * disabled ({@code NX_SEARCH_EXACT_MAX_ROWS=0}).
     */
    public static long routedHnswCount() {
        return ROUTED_HNSW.get();
    }

    /** A plain-search statement slower than this logs {@code vector_search_statement_slow}. */
    static final long SLOW_STATEMENT_MS = 1_000L;

    /** Most collection names one slow-statement line spells out; a wide flat search names the rest by count. */
    private static final int SLOW_LOG_MAX_NAMES = 8;

    private static volatile long slowStatementMs = SLOW_STATEMENT_MS;

    /** TEST SEAM (nexus-tu8wp.6): pin the slow-statement threshold. Pair with {@link #resetSlowStatementMsForTests()}. */
    public static void overrideSlowStatementMsForTests(long ms) {
        slowStatementMs = ms;
    }

    public static void resetSlowStatementMsForTests() {
        slowStatementMs = SLOW_STATEMENT_MS;
    }

    private static volatile int searchBoundOverrideMs = 0;

    /**
     * The statement bound of a single-statement search ({@code /search}, {@code /hybrid-search}, the scoped routes):
     * {@code NX_SEARCH_STATEMENT_TIMEOUT_MS}, or the test pin. It is the figure the typed timeout answer reports.
     */
    private static int searchBoundMs() {
        int o = searchBoundOverrideMs;
        return o > 0 ? o : PgSession.startupSearchStatementTimeoutMs();
    }

    /** TEST SEAM (search-503): pin the single-statement search bound. Pair with {@link #resetSearchBoundMsForTests()}. */
    public static void overrideSearchBoundMsForTests(int ms) {
        searchBoundOverrideMs = ms;
    }

    public static void resetSearchBoundMsForTests() {
        searchBoundOverrideMs = 0;
    }

    /**
     * The route named on the slow-statement line: {@code exact}; {@code hnsw} when the router is off
     * or the probe counted above the threshold, with the {@code hnsw.ef_search} the statement set after an
     * {@code @} (RDR-227: {@code hnsw@1000} is a single collection walking the leaf at the widest value);
     * {@code unrouted} when the router is on but the probe never produced a count (it threw, so no route was
     * decided and the statement did not run). {@code exact} does not name ef_search, which it ignores.
     */
    public static String slowRouteLabel(int exactMaxRows, boolean exact, int probedRows, int efSearch) {
        if (exact) {
            return "exact";
        }
        return exactMaxRows > 0 && probedRows < 0 ? "unrouted" : "hnsw@" + efSearch;
    }

    /** How many statements the arm-phases line names (RDR-227 Step 1). */
    private static final int TOP_STATEMENTS = 3;

    /**
     * One fan-out arm's statement, for the request's {@code top_statements} field (RDR-227 Step 1).
     * {@code completed} is false for a statement that ran and did not return (a timeout, an error);
     * {@code statementNanos} is then the time it ran.
     */
    public record ArmStatement(String collection, boolean exact, int efSearch, long statementNanos,
                               boolean completed) {}

    /**
     * The {@code top_statements} value of the arm-phases line: the {@code limit} largest statement times of
     * the request, largest first, each as {@code collection:route:ef_search:statement_ms} (route {@code exact}
     * or {@code hnsw}), comma-separated with no spaces. A statement that ran and did not return (a timeout, an
     * error) is listed with the time it ran and a trailing {@code !} ({@code coll:hnsw:1000:30001!}), because
     * the slowest statements are the ones most worth naming. An arm that never started a statement (refused
     * at the gate, a failed probe) has no statement time and is not listed. Empty when no arm started a
     * statement. The per-arm
     * collection, route and time otherwise exist only in the DEBUG per-arm line, which the cloud engine does
     * not emit (RDR-227, the Phase 2 gate reads this field).
     */
    public static String topStatements(List<ArmStatement> arms, int limit) {
        return arms.stream()
            .filter(a -> a.statementNanos() > 0L)
            .sorted(java.util.Comparator.comparingLong(ArmStatement::statementNanos).reversed())
            .limit(limit)
            .map(a -> a.collection() + ":" + (a.exact() ? "exact" : "hnsw") + ":" + a.efSearch() + ":"
                      + a.statementNanos() / 1_000_000L + (a.completed() ? "" : "!"))
            .collect(java.util.stream.Collectors.joining(","));
    }

    private static void logIfSlow(String[] colls, String route, int probedRows, long elapsedNanos,
                                  boolean completed) {
        long ms = elapsedNanos / 1_000_000L;
        if (ms < slowStatementMs) {
            return;
        }
        String names = colls.length <= SLOW_LOG_MAX_NAMES
            ? String.join(",", colls)
            : String.join(",", java.util.Arrays.copyOf(colls, SLOW_LOG_MAX_NAMES))
              + ",+" + (colls.length - SLOW_LOG_MAX_NAMES) + "_more";
        log.warn("event=vector_search_statement_slow route={} probed_rows={} elapsed_ms={} "
                 + "collection_count={} collections={} completed={}",
                 route, probedRows, ms, colls.length, names, completed);
    }

    /** Maps one {@code plain_search_<dim>} record to the flat search row shape (shared by both routes). */
    private static Map<String, Object> searchRow(Record rec) {
        Map<String, Object> row = new LinkedHashMap<>();
        row.put("id",         rec.get("id", String.class));
        row.put("content",    rec.get("content", String.class));
        row.put("distance",   rec.get("distance", Double.class));
        row.put("collection", rec.get("collection", String.class));
        // RDR-169 Phase B fix round 1 (Gap 2, T2 critique-nexus-zw2em-
        // rdr169-phase-b-2026-09-11): additive, alongside the already-
        // nullable content -- plain_search_<dim> now selects it
        // (vectors-015-retention-search-return.xml).
        row.put("retention",  rec.get("retention", String.class));
        JSONB meta = rec.get("metadata", JSONB.class);
        row.putAll(fromJson(meta != null ? meta.data() : null));
        return row;
    }

    /**
     * The collection of the nearest row of a plain search statement, read from the jOOQ record (never from the row
     * map, whose flattened metadata could shadow {@code distance} or {@code collection}); {@code null} for no rows.
     */
    private static String nearestCollection(Result<? extends Record> result) {
        String nearest = null;
        Double best = null;
        for (Record rec : result) {
            Double d = rec.get("distance", Double.class);
            if (d != null && (best == null || d < best)) {
                best = d;
                nearest = rec.get("collection", String.class);
            }
        }
        return nearest;
    }

    private static List<Map<String, Object>> plainSearchRows(Result<? extends Record> result) {
        List<Map<String, Object>> rows = new ArrayList<>(result.size());
        for (Record rec : result) {
            rows.add(searchRow(rec));
        }
        return rows;
    }

    /**
     * As {@link #plainSearchRows}, but each row travels with its merge sort key read from the jOOQ
     * record itself, never from the row map: the map has stored metadata flattened into it, so a
     * metadata key named {@code id}, {@code distance} or {@code collection} could otherwise shadow
     * the key the merge orders by.
     */
    private static List<Candidate> plainSearchCandidates(Result<? extends Record> result) {
        List<Candidate> out = new ArrayList<>(result.size());
        for (Record rec : result) {
            out.add(new Candidate(rec.get("distance", Double.class), rec.get("id", String.class),
                                  rec.get("collection", String.class), searchRow(rec)));
        }
        return out;
    }

    // ── Per-collection top-K fan-out (nexus-tu8wp.1) ─────────────────────────

    /** Most collections one {@link #searchPerCollection} request may name. */
    public static final int MAX_FANOUT_COLLECTIONS = 256;

    /** Per-collection top-K ceiling (the same 300 ceiling as every other paged read). */
    public static final int MAX_PER_COLLECTION_K = 300;

    /** Global cut ceiling: four full {@link #MAX_PER_COLLECTION_K} pages. */
    public static final int MAX_FANOUT_LIMIT = 1200;

    /** Env name of the per-request fan-out parallelism override. */
    public static final String FANOUT_CONCURRENCY_ENV = "NX_SEARCH_FANOUT_CONCURRENCY";

    /** Env name of the cross-request cap on fan-out arms in flight (see {@link #fanoutArmPermits}). */
    public static final String FANOUT_ARM_PERMITS_ENV = "NX_SEARCH_FANOUT_ARM_PERMITS";

    /** Env name of the aggregate wall budget of one fan-out, in milliseconds. */
    public static final String FANOUT_BUDGET_MS_ENV = "NX_SEARCH_FANOUT_BUDGET_MS";

    /**
     * Default aggregate wall budget of one fan-out: 25 s, the public edge's 30 s upstream bound minus a 5 s margin, so the
     * engine answers (the unfinished collections reported per collection) before the edge gives up. 20 s until 2026-12-22
     * (nexus-w47y6.19): cold K=6 walls reach 23.6 s.
     */
    static final long DEFAULT_FANOUT_BUDGET_MS = 25_000L;

    /**
     * Default cross-request cap on fan-out arms in flight: 10, held to {@link #fanoutArmPermitCeiling} (so {@code min(10, pool - 2)}).
     * It was {@code pool / 2} until 2026-12-22 (nexus-w47y6.19).
     */
    static final int DEFAULT_FANOUT_ARM_PERMITS = 10;

    /** Upper bound on the budget override: the same ceiling as the search statement bound. */
    static final long MAX_FANOUT_BUDGET_MS = 600_000L;

    /**
     * Why one collection of a {@link #searchPerCollection} request returned no rows. The wire
     * names are a stable contract (the client branches on them); the human text rides beside them
     * in {@link PerCollectionStat#error()}.
     */
    public enum ArmErrorKind {
        /** The query vector's width does not match the collection's dispatch dimension (nexus-9tsdf). */
        DIMENSION_MISMATCH("dimension_mismatch"),
        /** The collection's dispatch dimension has no {@code plain_search} function. */
        UNSUPPORTED_DIMENSION("unsupported_dimension"),
        /** Its statement ran into the search statement bound (SQLSTATE 57014). */
        STATEMENT_TIMEOUT("statement_timeout"),
        /** The fan-out's aggregate wall budget was spent before, or while, it ran. */
        FANOUT_BUDGET_EXHAUSTED("fanout_budget_exhausted");

        private final String wire;

        ArmErrorKind(String wire) {
            this.wire = wire;
        }

        /** The value sent on the wire. */
        public String wire() {
            return wire;
        }
    }

    /**
     * What one collection contributed to a {@link #searchPerCollection} request. Every figure is
     * about the collection's own top-K and is taken BEFORE the global {@code limit} cut: the cut
     * is applied to a bounded heap as arms finish, but raw count, drop count and the two minimum
     * distances are computed over each arm's full row set when the arm completes.
     *
     * @param collection          the collection searched
     * @param rawCount            rows its top-K returned, before the threshold (0 on error)
     * @param dropped             rows the client-sent threshold removed
     * @param minRawDistance      smallest raw distance, {@code null} when it returned nothing
     * @param minDroppedDistance  smallest distance among the dropped rows, {@code null} if none
     * @param error               the failure text when the collection returned no rows, else {@code null}
     * @param errorKind           the stable failure kind (set exactly when {@code error} is), else {@code null}
     * @param routeStatus         RDR-134 Step 3: the {@code topic_route} status of the collection ({@code routed},
     *                            {@code no_topics}, {@code fallback} or {@code skipped}, see {@link TopicRoute.Status}),
     *                            {@code null} when the request carried no {@code topic_route} naming a collection, and
     *                            when the collection's arm ended with an {@code error} (it is never {@code skipped} then)
     * @param routeError          a short text when the route degraded this collection (coverage, centroid ranking or
     *                            topic search failed), else {@code null}
     * @param routeCoverage       the coverage ratio the route read, where the collection had centroids and chunks
     * @param routeTopics         the number of topics the route kept, where the centroid ranking ran
     */
    public record PerCollectionStat(String collection, int rawCount, int dropped,
                                    Double minRawDistance, Double minDroppedDistance,
                                    String error, ArmErrorKind errorKind, String routeStatus, String routeError,
                                    Double routeCoverage, Integer routeTopics) {
        /** A stat of a request without a topic route. */
        public PerCollectionStat(String collection, int rawCount, int dropped, Double minRawDistance,
                                 Double minDroppedDistance, String error, ArmErrorKind errorKind) {
            this(collection, rawCount, dropped, minRawDistance, minDroppedDistance, error, errorKind, null, null, null,
                 null);
        }
    }

    /**
     * Result of {@link #searchPerCollection}: the merged, enriched rows (at most {@code limit}),
     * one stat per surviving collection in request order, the query-embedding token count, the
     * names dropped as unregistered, and the most rows the merge held at once
     * ({@code peakRetainedRows}, never more than {@code limit}; a diagnostic, not on the wire).
     * {@code embeddingDim} is the width of the {@code embedding_b64} vectors on the rows when the request
     * asked for embeddings ({@code include_embeddings}), else {@code 0}.
     */
    public record PerCollectionResult(List<Map<String, Object>> rows, List<PerCollectionStat> perCollection,
                                      long tokens, List<String> skippedCollections, int peakRetainedRows,
                                      int embeddingDim, List<Map<String, Object>> lexicalRows,
                                      List<LexicalStat> lexical, QueryVector queryVector) {
        /**
         * A result with no query-ring vector (nexus-4lnn1.1.3 adds {@code queryVector}: the query's vector with the
         * one arm it may enter the recall canary's ring of, or {@code null}).
         */
        public PerCollectionResult(List<Map<String, Object>> rows, List<PerCollectionStat> perCollection,
                                   long tokens, List<String> skippedCollections, int peakRetainedRows,
                                   int embeddingDim, List<Map<String, Object>> lexicalRows,
                                   List<LexicalStat> lexical) {
            this(rows, perCollection, tokens, skippedCollections, peakRetainedRows, embeddingDim, lexicalRows,
                 lexical, null);
        }

        /** A result of a request that did not ask for the lexical leg. */
        public PerCollectionResult(List<Map<String, Object>> rows, List<PerCollectionStat> perCollection,
                                   long tokens, List<String> skippedCollections, int peakRetainedRows,
                                   int embeddingDim) {
            this(rows, perCollection, tokens, skippedCollections, peakRetainedRows, embeddingDim, List.of(),
                 List.of());
        }

        /** A result of a request that did not ask for embeddings ({@code embeddingDim} 0). */
        public PerCollectionResult(List<Map<String, Object>> rows, List<PerCollectionStat> perCollection,
                                   long tokens, List<String> skippedCollections, int peakRetainedRows) {
            this(rows, perCollection, tokens, skippedCollections, peakRetainedRows, 0);
        }
    }

    /**
     * The lexical arm of one collection in a {@link #searchPerCollection} request that asked for it
     * ({@code lexical}, nexus-xd2rc), aligned with {@link PerCollectionResult#perCollection()}.
     *
     * @param count     rows the collection's text-gated statement returned (0 on error), less any row the
     *                  {@code sensitivity=exclude} race drop removed after the statement ran (nexus-rfvyy.7.17)
     * @param ids       their ids, best first; every one is in the response, as a vector row or as a
     *                  {@link PerCollectionResult#lexicalRows()} row, so a row the race drop removed is not listed.
     *                  Empty when the collection's vector arm failed: its lexical rows are not served either
     * @param error     the failure text when the lexical statement returned nothing, else {@code null}
     * @param errorKind the stable failure kind (set exactly when {@code error} is), else {@code null}
     */
    public record LexicalStat(int count, List<String> ids, String error, ArmErrorKind errorKind) {}

    /** What bounded one arm's statement: the search bound, the fan-out budget, or the request budget. */
    enum Limiter { SEARCH, FANOUT, REQUEST }

    /** An arm's statement bound and which of the three limits set it. */
    record ArmBound(int timeoutMs, Limiter limiter) {}

    /** An arm found the fan-out's aggregate wall budget spent; isolated to that collection. */
    static final class FanoutBudgetSpentException extends RuntimeException {
        FanoutBudgetSpentException(String message) {
            super(message);
        }
    }

    /** One merge candidate: the sort key read from the jOOQ record, and the row that goes on the wire. */
    record Candidate(double distance, String id, String collection, Map<String, Object> row) {}

    /** Total order of the merge: distance, then id, then collection (deterministic across arrival orders). */
    static final Comparator<Candidate> MERGE_ORDER = Comparator
        .comparingDouble(Candidate::distance)
        .thenComparing(Candidate::id)
        .thenComparing(Candidate::collection);

    /**
     * Streaming bounded merge: each arm hands its rows over as it completes, and the merge keeps
     * only the best {@code limit} survivors, in a heap with the worst on top. Per-collection stats
     * are computed from the arm's full row set at that moment, so nothing about a finished arm is
     * retained beyond its stat and whatever it contributed to the heap. Rows held by the merge are
     * at most {@code limit}; the transient extra is the rows of arms still in flight.
     */
    private static final class FanoutMerger {
        private final int limit;
        private final PriorityQueue<Candidate> worstOnTop;
        private final PerCollectionStat[] stats;
        /** RDR-134 Step 3: per slot, what the route decided, for a request that reports one; null when none reports. */
        private TopicRouteArm.Attempt[] route;
        private int peak;

        FanoutMerger(int collections, int limit) {
            this.limit = limit;
            this.worstOnTop = new PriorityQueue<>(MERGE_ORDER.reversed());
            this.stats = new PerCollectionStat[collections];
        }

        synchronized void accept(int slot, String collection, Double threshold, List<Candidate> candidates) {
            int dropped = 0;
            Double minRaw = null;
            Double minDropped = null;
            for (Candidate c : candidates) {
                double d = c.distance();
                if (minRaw == null || d < minRaw) {
                    minRaw = d;
                }
                if (threshold != null && d > threshold) {
                    dropped++;
                    if (minDropped == null || d < minDropped) {
                        minDropped = d;
                    }
                } else {
                    offer(c);
                }
            }
            stats[slot] = new PerCollectionStat(collection, candidates.size(), dropped, minRaw, minDropped,
                                                null, null);
        }

        synchronized void error(int slot, String collection, ArmErrorKind kind, String text) {
            stats[slot] = new PerCollectionStat(collection, 0, 0, null, null, text, kind);
        }

        synchronized boolean isSettled(int slot) {
            return stats[slot] != null;
        }

        private void offer(Candidate c) {
            if (worstOnTop.size() < limit) {
                worstOnTop.add(c);
            } else if (MERGE_ORDER.compare(c, worstOnTop.peek()) < 0) {
                worstOnTop.poll();
                worstOnTop.add(c);
            }
            peak = Math.max(peak, worstOnTop.size());
        }

        /** The request reports the route's decision on every collection that has one. */
        synchronized void reportRoute() {
            route = new TopicRouteArm.Attempt[stats.length];
        }

        synchronized void route(int slot, TopicRouteArm.Attempt attempt) {
            route[slot] = attempt;
        }

        /** The collections whose arm was routed (status {@code routed}). */
        synchronized Set<String> routedCollections() {
            Set<String> out = new HashSet<>();
            if (route != null) {
                for (int i = 0; i < stats.length; i++) {
                    if (stats[i] != null && route[i] != null && route[i].status() == TopicRoute.Status.ROUTED) {
                        out.add(stats[i].collection());
                    }
                }
            }
            return out;
        }

        /**
         * The stats, with the route's decision on each when the request reports one. A collection whose arm ended with
         * an error carries no status: its arm may have failed before the route decided, and "skipped" would be a claim
         * about a collection that was never searched. Its other route keys, if the route got that far, stay.
         */
        synchronized List<PerCollectionStat> stats() {
            if (route == null) {
                return List.of(stats);
            }
            List<PerCollectionStat> out = new ArrayList<>(stats.length);
            for (int i = 0; i < stats.length; i++) {
                PerCollectionStat s = stats[i];
                TopicRouteArm.Attempt a = route[i];
                String status = a == null || s.error() != null ? null : a.status().wire();
                out.add(a == null ? s : new PerCollectionStat(s.collection(), s.rawCount(), s.dropped(),
                    s.minRawDistance(), s.minDroppedDistance(), s.error(), s.errorKind(), status, a.error(),
                    a.coverage(), a.topics()));
            }
            return out;
        }

        synchronized int peakRetained() {
            return peak;
        }

        /** The retained survivors, best first. */
        synchronized List<Candidate> drainBestFirst() {
            List<Candidate> all = new ArrayList<>(worstOnTop);
            all.sort(MERGE_ORDER);
            return all;
        }
    }

    /** The wire rows of {@code candidates}, in order. */
    private static List<Map<String, Object>> rowsOf(List<Candidate> candidates) {
        List<Map<String, Object>> rows = new ArrayList<>(candidates.size());
        for (Candidate c : candidates) {
            rows.add(c.row());
        }
        return rows;
    }

    /**
     * The lexical arms of a {@link #searchPerCollection} request (nexus-xd2rc): each collection's
     * text-gated rows, held apart from the bounded vector merge until every arm has settled, then
     * unioned in by {@link #union}.
     */
    private static final class LexicalLeg {
        private final List<Candidate>[] rows;
        private final String[] errors;
        private final ArmErrorKind[] kinds;
        private final boolean[] settled;

        @SuppressWarnings("unchecked")
        LexicalLeg(int collections) {
            this.rows = new List[collections];
            this.errors = new String[collections];
            this.kinds = new ArmErrorKind[collections];
            this.settled = new boolean[collections];
        }

        synchronized void accept(int slot, List<Candidate> candidates) {
            rows[slot] = candidates;
            settled[slot] = true;
        }

        synchronized void error(int slot, ArmErrorKind kind, String text) {
            errors[slot] = text;
            kinds[slot] = kind;
            settled[slot] = true;
        }

        synchronized boolean isSettled(int slot) {
            return settled[slot];
        }

        /**
         * The rows the vector survivors do not already hold, best first, and one stat per collection.
         * A row both legs returned keeps its vector copy (already among {@code survivors}). A lexical row
         * is exempt from its collection's threshold and from the {@code limit} cut, so a lexical row
         * whose vector copy either removed comes back here. A collection whose vector arm failed
         * contributes no lexical rows: the client reads that collection as failed.
         */
        synchronized Union union(List<PerCollectionStat> vectorStats, List<Candidate> survivors) {
            Set<String> held = new HashSet<>(survivors.size() * 2);
            for (Candidate c : survivors) {
                held.add(c.collection() + "\u0000" + c.id());
            }
            List<Candidate> extras = new ArrayList<>();
            List<LexicalStat> stats = new ArrayList<>(rows.length);
            for (int slot = 0; slot < rows.length; slot++) {
                PerCollectionStat vector = vectorStats.get(slot);
                List<Candidate> mine = rows[slot] == null ? List.of() : rows[slot];
                if (errors[slot] != null || vector == null || vector.error() != null) {
                    stats.add(new LexicalStat(mine.size(), List.of(), errors[slot], kinds[slot]));
                    continue;
                }
                List<String> ids = new ArrayList<>(mine.size());
                for (Candidate c : mine) {
                    ids.add(c.id());
                    if (held.add(c.collection() + "\u0000" + c.id())) {
                        extras.add(c);
                    }
                }
                stats.add(new LexicalStat(mine.size(), ids, null, null));
            }
            extras.sort(MERGE_ORDER);
            return new Union(extras, stats);
        }

        record Union(List<Candidate> extras, List<LexicalStat> stats) {}
    }

    /** Where an arm's isolated failure is recorded: its collection's vector stat or its lexical stat. */
    @FunctionalInterface
    private interface ArmErrorSink {
        void error(ArmErrorKind kind, String text);
    }

    /**
     * One unit of fan-out work: a collection's vector arm, or its lexical arm, or (nexus-bbtc2, {@code probe}) the
     * lexical leg's one shared text-gate probe, which belongs to no collection and runs first.
     */
    private record ArmTask(int slot, boolean lexical, boolean probe) {
        ArmTask(int slot, boolean lexical) {
            this(slot, lexical, false);
        }

        static ArmTask sharedProbe() {
            return new ArmTask(-1, true, true);
        }
    }

    /** Per-arm scratch: which limit set the arm's CURRENT statement bound, and the bound itself. */
    static final class ArmRun {
        volatile Limiter limiter = Limiter.SEARCH;
        volatile int boundMs;
        /** nexus-tao37 follow-up (RDR-226 Phase 0): where one arm's time goes. */
        final ArmPhases phases = new ArmPhases();
    }

    /**
     * Phase timings of one fan-out arm (RDR-226 Phase 0, 2026-10-09). On a fork the 61 knowledge arms'
     * statements took 531 ms serially while production's arms summed to ~5,554 ms, so the arm time is mostly
     * NOT the search statement: these split it into the permit wait, the connection plus the batched GUC
     * stamp ({@code setup}), the router probe, and the statement. The remainder (commit, row conversion)
     * is the arm total minus these four. Written by the arm's own thread, read after the fan-out joins.
     */
    static final class ArmPhases {
        volatile long permitWaitNanos;
        volatile long setupNanos;
        volatile long probeNanos;
        volatile long statementNanos;
        volatile boolean exact;
        volatile int probedRows = -1;
        /** The {@code hnsw.ef_search} the arm's settings batch set (an arm the probe sends exact ignores it). */
        volatile int efSearch = -1;
        /** True when the statement ran HNSW at the widest ef_search by the single-collection rule (RDR-227). */
        volatile boolean walkedWide;
        /** False when the statement started and did not return (a timeout, an error); its time is still stamped. */
        volatile boolean completed;
        /** The route label of the statement ({@link #slowRouteLabel}), stamped when it ends, whatever way it ended. */
        volatile String route = "unrouted";
    }

    /** Per-request sums and maxima of {@link ArmPhases}; {@code other} is the arm total minus the four phases. */
    static final class ArmPhaseTotals {
        int arms;
        int exactArms;
        /** Arms that ran HNSW at the widest {@code hnsw.ef_search} by the single-collection rule (RDR-227 Step 1). */
        int ef1000Arms;
        /** Statement time of the arms that were not routed exact (the HNSW route), summed and maxed. */
        long hnswStatementNanos;
        long maxHnswStatementNanos;
        long permitWaitNanos;
        long setupNanos;
        long probeNanos;
        long statementNanos;
        long otherNanos;
        long maxPermitWaitNanos;
        long maxSetupNanos;
        long maxProbeNanos;
        long maxStatementNanos;

        void add(ArmPhases p, long armNanos) {
            arms++;
            if (p.exact) {
                exactArms++;
            } else {
                if (p.walkedWide) {
                    ef1000Arms++;
                }
                hnswStatementNanos += p.statementNanos;
                maxHnswStatementNanos = Math.max(maxHnswStatementNanos, p.statementNanos);
            }
            permitWaitNanos += p.permitWaitNanos;
            setupNanos += p.setupNanos;
            probeNanos += p.probeNanos;
            statementNanos += p.statementNanos;
            otherNanos += Math.max(0L, armNanos - p.permitWaitNanos - p.setupNanos - p.probeNanos - p.statementNanos);
            maxPermitWaitNanos = Math.max(maxPermitWaitNanos, p.permitWaitNanos);
            maxSetupNanos = Math.max(maxSetupNanos, p.setupNanos);
            maxProbeNanos = Math.max(maxProbeNanos, p.probeNanos);
            maxStatementNanos = Math.max(maxStatementNanos, p.statementNanos);
        }
    }

    /**
     * Resolve the per-request fan-out parallelism: {@code NX_SEARCH_FANOUT_CONCURRENCY} when it is
     * a positive integer, else {@code max(1, poolSize / 2)}, never above the pool size. A malformed
     * or non-positive value takes the default with a warning, never a crash at boot.
     *
     * @param raw      the env value, or {@code null}
     * @param poolSize the connection pool size the default derives from and the override clamps to
     */
    static int fanoutParallelism(String raw, int poolSize) {
        int dflt = Math.max(1, poolSize / 2);
        return Math.max(1, Math.min(positiveIntOrDefault(FANOUT_CONCURRENCY_ENV, raw, dflt), poolSize));
    }

    /**
     * Connections the fan-out arm gate leaves to everything that is not a fan-out arm: {@code /health}, writes,
     * plain search, the request thread's own lookups (nexus-wym0l). The arm cap is never above
     * {@code poolSize - FANOUT_ARM_POOL_HEADROOM}, so a deployment that raises the pool, or sets
     * {@code NX_SEARCH_FANOUT_ARM_PERMITS} high, cannot hand every connection to the arms.
     */
    static final int FANOUT_ARM_POOL_HEADROOM = 2;

    /** The most arm permits a pool of {@code poolSize} allows: {@code max(1, poolSize - headroom)}. */
    static int fanoutArmPermitCeiling(int poolSize) {
        return Math.max(1, poolSize - FANOUT_ARM_POOL_HEADROOM);
    }

    /**
     * Resolve the cross-request cap on fan-out arms in flight: {@code NX_SEARCH_FANOUT_ARM_PERMITS}
     * when it is a positive integer, else {@link #DEFAULT_FANOUT_ARM_PERMITS} (10), in both cases never above
     * {@link #fanoutArmPermitCeiling} ({@code max(1, poolSize - 2)}). At the default pool of 12 the default
     * leaves two connections for {@code /health}, writes and plain search, less any held by export and import sessions; the ceiling is what an override or the default is held to, so the cap follows the pool instead
     * of a number that was right for one pool size.
     */
    static int fanoutArmPermits(String raw, int poolSize) {
        int dflt = DEFAULT_FANOUT_ARM_PERMITS;
        return Math.max(1, Math.min(positiveIntOrDefault(FANOUT_ARM_PERMITS_ENV, raw, dflt),
                                    fanoutArmPermitCeiling(poolSize)));
    }

    /**
     * Resolve the arm permit count once at boot, create the cross-request gate with it, and log it (nexus-wym0l).
     * @return the effective number of arm permits
     */
    public int startupFanoutArmPermits() {
        int effective = logFanoutArmPermits(System.getenv(FANOUT_ARM_PERMITS_ENV), tenantScope.poolSize());
        tenantScope.fanoutArmGate(effective);
        return effective;
    }

    /**
     * Resolve and log the arm permit count. A value the operator SET above the pool's ceiling is clamped and logged at WARN, naming
     * both; the unset default of 10 clamping on a pool under 12 only shows in the info line (nexus-w47y6.19).
     */
    static int logFanoutArmPermits(String raw, int pool) {
        int dflt = DEFAULT_FANOUT_ARM_PERMITS;
        int ceiling = fanoutArmPermitCeiling(pool);
        int configured = positiveIntOrDefault(FANOUT_ARM_PERMITS_ENV, raw, dflt);
        int effective = fanoutArmPermits(raw, pool);
        log.info("event=search_fanout_arm_permits effective={} pool_size={} default={} ceiling={} "
                 + "configured={} source={}",
                 effective, pool, dflt, ceiling, configured,
                 raw == null || raw.isBlank() ? "default" : FANOUT_ARM_PERMITS_ENV);
        if (configured > ceiling && raw != null && !raw.isBlank()) {
            log.warn("event=search_fanout_arm_permits_clamped configured={} effective={} pool_size={} "
                     + "headroom={} name={}",
                     configured, effective, pool, FANOUT_ARM_POOL_HEADROOM, FANOUT_ARM_PERMITS_ENV);
        }
        return effective;
    }

    /**
     * Resolve the fan-out's aggregate wall budget in milliseconds: {@code NX_SEARCH_FANOUT_BUDGET_MS}
     * when it is an integer in {@code 1..}{@link #MAX_FANOUT_BUDGET_MS}, else
     * {@link #DEFAULT_FANOUT_BUDGET_MS}. A malformed or out-of-range value takes the default with a
     * warning; it is a tuning knob, and a typo must not stop the engine from booting.
     */
    static long fanoutBudgetMs(String raw) {
        if (raw == null || raw.isBlank()) {
            return DEFAULT_FANOUT_BUDGET_MS;
        }
        try {
            long v = Long.parseLong(raw.trim());
            if (v >= 1 && v <= MAX_FANOUT_BUDGET_MS) {
                return v;
            }
        } catch (NumberFormatException ignored) {
            // falls through to the warning
        }
        log.warn("event=search_fanout_setting_invalid name={} raw={} using={} expected=integer_1_to_{}",
                 FANOUT_BUDGET_MS_ENV, raw, DEFAULT_FANOUT_BUDGET_MS, MAX_FANOUT_BUDGET_MS);
        return DEFAULT_FANOUT_BUDGET_MS;
    }

    private static int positiveIntOrDefault(String envName, String raw, int dflt) {
        if (raw == null || raw.isBlank()) {
            return dflt;
        }
        try {
            int v = Integer.parseInt(raw.trim());
            if (v >= 1) {
                return v;
            }
        } catch (NumberFormatException ignored) {
            // falls through to the warning
        }
        log.warn("event=search_fanout_setting_invalid name={} raw={} using={} expected=positive_integer",
                 envName, raw, dflt);
        return dflt;
    }

    private static long ceilMillis(long nanos) {
        return Math.max(1L, (nanos + 999_999L) / 1_000_000L);
    }

    /**
     * The statement bound for one arm, evaluated at the moment the statement is about to run:
     * {@code min(search bound, fan-out budget remaining, request budget remaining)}, never below
     * 1 ms (to Postgres {@code 0} means DISABLED). {@code requestDeadlineNanos ==}
     * {@link RequestDeadlineProbe#NONE} (no request context: direct, in-process callers) leaves
     * the request budget out. When two limits tie, the more external one is named.
     *
     * @throws RequestDeadlineExceededException when the request's budget is already spent: a
     *         whole-request failure
     * @throws FanoutBudgetSpentException when the fan-out's budget is already spent: isolated to
     *         the collection whose arm asked
     */
    static ArmBound armBound(long requestDeadlineNanos, long fanoutDeadlineNanos, long nowNanos,
                             int searchBoundMs) {
        long requestRemaining = Long.MAX_VALUE;
        if (requestDeadlineNanos != RequestDeadlineProbe.NONE) {
            requestRemaining = requestDeadlineNanos - nowNanos;
            if (requestRemaining <= 0L) {
                throw new RequestDeadlineExceededException(
                    "request budget spent before a per-collection search statement could start",
                    RequestDeadlineExceededException.DEFAULT_RETRY_AFTER_SECONDS);
            }
        }
        long fanoutRemaining = fanoutDeadlineNanos - nowNanos;
        if (fanoutRemaining <= 0L) {
            throw new FanoutBudgetSpentException(
                "fan-out budget spent before this collection's search statement could start");
        }
        long bound = searchBoundMs;
        Limiter limiter = Limiter.SEARCH;
        long fanoutMs = ceilMillis(fanoutRemaining);
        if (fanoutMs <= bound) {
            bound = fanoutMs;
            limiter = Limiter.FANOUT;
        }
        if (requestRemaining != Long.MAX_VALUE) {
            long requestMs = ceilMillis(requestRemaining);
            if (requestMs <= bound) {
                bound = requestMs;
                limiter = Limiter.REQUEST;
            }
        }
        return new ArmBound((int) bound, limiter);
    }

    /**
     * Per-collection top-K search over ONE embedding model group: the new
     * {@code POST /v1/vectors/search-per-collection} route's engine half (nexus-tu8wp.1).
     *
     * <p><strong>Why per-collection arms and not one flat {@code LIMIT}.</strong> A flat
     * {@code plain_search_<dim>(q, [A, B, ...], n)} returns the {@code n} nearest chunks of the
     * UNION, so one dense collection can take every slot and a small one returns zero rows (the
     * client's old over-fetch floor existed to paper over exactly that). Each arm here is the
     * single-collection call, {@code plain_search_<dim>(q, [c], k)}: byte-identical SQL to the
     * pre-batching client fan-out, so each collection yields its own top-{@code k}.
     *
     * <p><strong>Execution.</strong> The query is embedded ONCE, on the request thread, before any
     * connection is borrowed. The arms then run on a bounded set of virtual-thread workers
     * ({@code parallelism}, see {@link #fanoutParallelism}), each arm in its own
     * {@code tenantScope.withTenant} transaction with the serving GUCs and its own exact re-run
     * ({@link #exactOnUnderReturn}, nexus-bq06h), so a starved small collection is repaired on its
     * own statement. The tenant id and the request deadline are captured on the request thread and
     * passed in as arguments: the workers never read {@code RequestContext}'s thread-locals.
     *
     * <p><strong>Concurrency across requests.</strong> Every arm takes one permit from a gate that
     * is shared by ALL fan-out requests on the same pool ({@link TenantScope#fanoutArmGate}, default
     * {@link #DEFAULT_FANOUT_ARM_PERMITS}, never above {@code pool - 2}) BEFORE it asks for an admission permit or a connection. An arm waiting
     * for its slot therefore holds nothing. Fan-outs alone leave at least two connections of the pool for {@code /health},
     * writes and plain search; export and import sessions hold connections too (up to 60 minutes each), so while they are open fewer remain.
     *
     * <p><strong>Time.</strong> A statement's bound is {@code min(search bound, fan-out budget
     * remaining, request budget remaining)}, computed INSIDE the transaction at the moment the bound
     * is set (after admission and the connection wait, and again before an exact re-run), so queueing
     * is charged to the arm. The fan-out budget ({@link #FANOUT_BUDGET_MS_ENV}, default 25 s, counted
     * from entry to this method) sits under the public edge's 30 s upstream bound: collections whose
     * arms have not started when it is spent are reported per collection
     * ({@link ArmErrorKind#FANOUT_BUDGET_EXHAUSTED}) rather than run, and the arms still in flight
     * are bounded by what is left of it. No new arm launches once the budget is spent or any
     * whole-request failure has been seen.
     *
     * <p><strong>Failure.</strong> ISOLATED to the collection (its {@link PerCollectionStat#error()}
     * and {@link PerCollectionStat#errorKind()} say why, and the others are served): a query vector
     * whose width does not match the collection's dispatch dimension
     * ({@link ArmErrorKind#DIMENSION_MISMATCH}), an unsupported dimension
     * ({@link ArmErrorKind#UNSUPPORTED_DIMENSION}), a statement timeout at the search bound
     * ({@link ArmErrorKind#STATEMENT_TIMEOUT}, Sam 2026-10-05: a deterministic slow collection must
     * not 503 every search of its group), and the fan-out budget
     * ({@link ArmErrorKind#FANOUT_BUDGET_EXHAUSTED}). WHOLE-REQUEST: pool or admission exhaustion and an
     * expired request budget (including a statement cancelled by the request budget's bound), which
     * keep their typed shapes, and any other transient SQL failure (connection loss, shutdown,
     * serialization, resource exhaustion, a lock timeout), which becomes a
     * {@link SearchFanoutTransientException}. Anything else propagates unchanged.
     *
     * <p><strong>Merge and memory.</strong> As each arm completes, its rows are cut by the
     * collection's client-sent threshold (a row is dropped when {@code distance > threshold}; no entry
     * or {@code null} means no threshold), its stats are taken over its full row set, and the
     * survivors are offered to a heap that keeps only the best {@code limit} by
     * {@code (distance, id, collection)}. The merge never holds more than {@code limit} rows; beyond
     * that a request holds only the rows of arms still in flight ({@code workers x per_collection_k}),
     * not every arm's rows. {@link #enrichSearchRows} then runs once over the survivors. Distances
     * are compared across collections only because the request is one embedding model (enforced here).
     *
     * @param thresholds per-collection distance thresholds; keys must be among {@code collectionNames}
     * @throws IllegalArgumentException on an out-of-range {@code perCollectionK} / {@code limit},
     *         too many collections, a {@code thresholds} key not in {@code collectionNames},
     *         mixed embedding models, or a malformed {@code where}
     */
    public PerCollectionResult searchPerCollection(String tenant, String queryText,
                                                   List<String> collectionNames,
                                                   int perCollectionK, int limit,
                                                   Map<String, Double> thresholds,
                                                   Map<String, Object> where,
                                                   boolean includeSourceUri) {
        return searchPerCollection(tenant, queryText, collectionNames, perCollectionK, limit,
                                   thresholds, where, includeSourceUri, defaultFanoutParallelism());
    }

    /** Resolved once per instance: {@code NX_SEARCH_FANOUT_CONCURRENCY} against this scope's pool. */
    private volatile int fanoutParallelismResolved;
    private volatile long fanoutBudgetMsResolved;

    private int defaultFanoutParallelism() {
        int v = fanoutParallelismResolved;
        if (v == 0) {
            v = fanoutParallelism(System.getenv(FANOUT_CONCURRENCY_ENV), tenantScope.poolSize());
            fanoutParallelismResolved = v;
        }
        return v;
    }

    /** Test seam: pin this instance's default fan-out budget; {@code 0} restores the env-resolved value. */
    public void overrideFanoutBudgetMsForTests(long ms) {
        fanoutBudgetMsResolved = ms;
    }

    private long defaultFanoutBudgetMs() {
        long v = fanoutBudgetMsResolved;
        if (v == 0L) {
            v = fanoutBudgetMs(System.getenv(FANOUT_BUDGET_MS_ENV));
            fanoutBudgetMsResolved = v;
        }
        return v;
    }

    /**
     * The three knobs a fan-out reads from the environment, made explicit so a test can set them
     * without touching process env.
     *
     * @param parallelism    arms of ONE request in flight at once, clamped to {@code [1, pool size]}
     * @param fanoutBudgetMs aggregate wall budget of the fan-out, counted from entry
     * @param searchBoundMs  the per-statement search bound ({@code NX_SEARCH_STATEMENT_TIMEOUT_MS})
     * @param selectiveGateMax the lexical arms' gate-match cutoff, {@link #SELECTIVE_GATE_MAX} in production: at or below
     *                       it an arm ranks the gated rows exactly, above it HNSW-first (a test pins a small one)
     * @param sharedLexicalProbe run the lexical arms' text-gate probe once for all collections instead of once per
     *                       arm (nexus-bbtc2, {@link #SHARED_LEXICAL_PROBE_ENV}); the rows are the same either way
     * @param probeWorkers   {@code max_parallel_workers_per_gather} for the shared probe's statement
     *                       ({@link LexicalGateProbe#PROBE_WORKERS_ENV}); {@code 0} is serial
     */
    public record FanoutSettings(int parallelism, long fanoutBudgetMs, int searchBoundMs, int selectiveGateMax,
                                 boolean sharedLexicalProbe, int probeWorkers) {
        /** The production settings for a lexical leg: the cutoff of {@link #SELECTIVE_GATE_MAX}, the shared probe by env. */
        public FanoutSettings(int parallelism, long fanoutBudgetMs, int searchBoundMs) {
            this(parallelism, fanoutBudgetMs, searchBoundMs, SELECTIVE_GATE_MAX,
                 sharedLexicalProbeEnabled(System.getenv(SHARED_LEXICAL_PROBE_ENV)));
        }

        /** As above with the cutoff and the sharing explicit; the probe's workers come from the environment. */
        public FanoutSettings(int parallelism, long fanoutBudgetMs, int searchBoundMs, int selectiveGateMax,
                              boolean sharedLexicalProbe) {
            this(parallelism, fanoutBudgetMs, searchBoundMs, selectiveGateMax, sharedLexicalProbe,
                 LexicalGateProbe.probeWorkers(System.getenv(LexicalGateProbe.PROBE_WORKERS_ENV)));
        }
    }

    /** The {@code probe_workers=} word of the lexical log line: the setting a shared probe ran with, else {@code none}. */
    private static String probeWorkersWord(SharedLexicalProbe share, int probeWorkers) {
        return share == null || share.kind() == SharedLexicalProbe.Kind.PENDING ? "none" : Integer.toString(probeWorkers);
    }

    /**
     * Environment switch for {@link FanoutSettings#sharedLexicalProbe} (nexus-bbtc2): {@code 0}, {@code off} or
     * {@code false} makes every lexical arm run its own text-gate probe, as before the shared probe existed. Anything
     * else, unset included, shares it.
     */
    public static final String SHARED_LEXICAL_PROBE_ENV = "NX_SEARCH_ROUTE_SHARED_PROBE";

    public static boolean sharedLexicalProbeEnabled(String raw) {
        if (raw == null) {
            return true;
        }
        String v = raw.strip().toLowerCase(java.util.Locale.ROOT);
        return !(v.equals("0") || v.equals("off") || v.equals("false"));
    }

    /** As above with an explicit {@code parallelism} (clamped to {@code [1, pool size]}); a test seam. */
    public PerCollectionResult searchPerCollection(String tenant, String queryText,
                                                   List<String> collectionNames,
                                                   int perCollectionK, int limit,
                                                   Map<String, Double> thresholds,
                                                   Map<String, Object> where,
                                                   boolean includeSourceUri,
                                                   int parallelism) {
        return searchPerCollection(tenant, queryText, collectionNames, perCollectionK, limit, thresholds,
            where, includeSourceUri,
            new FanoutSettings(parallelism, defaultFanoutBudgetMs(), PgSession.startupSearchStatementTimeoutMs()));
    }

    /**
     * As above, asking for each surviving row's stored vector as {@code embedding_b64}
     * ({@link #attachEmbeddings}); {@code includeEmbeddings == false} is the plain search.
     */
    public PerCollectionResult searchPerCollection(String tenant, String queryText,
                                                   List<String> collectionNames,
                                                   int perCollectionK, int limit,
                                                   Map<String, Double> thresholds,
                                                   Map<String, Object> where,
                                                   boolean includeSourceUri,
                                                   boolean includeEmbeddings) {
        return searchPerCollection(tenant, queryText, collectionNames, perCollectionK, limit, thresholds, where,
            includeSourceUri, includeEmbeddings, false);
    }

    /**
     * As above, with the lexical leg when {@code lexical} (nexus-xd2rc): each collection also runs
     * {@link #hybridSearch}'s text-gated statement as its own arm, top-{@code perCollectionK}, and its
     * rows come back in {@link PerCollectionResult#lexicalRows()} and {@link PerCollectionResult#lexical()}.
     */
    public PerCollectionResult searchPerCollection(String tenant, String queryText,
                                                   List<String> collectionNames,
                                                   int perCollectionK, int limit,
                                                   Map<String, Double> thresholds,
                                                   Map<String, Object> where,
                                                   boolean includeSourceUri,
                                                   boolean includeEmbeddings,
                                                   boolean lexical) {
        return searchPerCollection(tenant, queryText, collectionNames, perCollectionK, limit, thresholds, where,
            includeSourceUri, includeEmbeddings, lexical, (byte[][]) null);
    }

    /**
     * As above, restricted to an allow-list of chunk hashes (nexus-jypmj, RDR-232 {@code chash_allow}); {@code
     * null} is the unrestricted search, byte for byte. Every arm, the vector arm and the lexical arm alike, ranks
     * only the allowed rows of its collection, exactly (see {@link #searchWithTokens(String, String, List, int,
     * Map, boolean, byte[][])}).
     */
    public PerCollectionResult searchPerCollection(String tenant, String queryText,
                                                   List<String> collectionNames,
                                                   int perCollectionK, int limit,
                                                   Map<String, Double> thresholds,
                                                   Map<String, Object> where,
                                                   boolean includeSourceUri,
                                                   boolean includeEmbeddings,
                                                   boolean lexical,
                                                   byte[][] chashAllow) {
        return searchPerCollection(tenant, queryText, collectionNames, perCollectionK, limit, thresholds, where,
            includeSourceUri, includeEmbeddings, lexical,
            new FanoutSettings(defaultFanoutParallelism(), defaultFanoutBudgetMs(),
                               PgSession.startupSearchStatementTimeoutMs()), chashAllow);
    }

    /** As above with {@code sensitivity=exclude} (nexus-rfvyy.7.3); see the overload with {@link FanoutSettings}. */
    public PerCollectionResult searchPerCollection(String tenant, String queryText,
                                                   List<String> collectionNames,
                                                   int perCollectionK, int limit,
                                                   Map<String, Double> thresholds,
                                                   Map<String, Object> where,
                                                   boolean includeSourceUri,
                                                   boolean includeEmbeddings,
                                                   boolean lexical,
                                                   byte[][] chashAllow,
                                                   boolean excludeSensitive) {
        return searchPerCollection(tenant, queryText, collectionNames, perCollectionK, limit, thresholds, where,
            includeSourceUri, includeEmbeddings, lexical,
            new FanoutSettings(defaultFanoutParallelism(), defaultFanoutBudgetMs(),
                               PgSession.startupSearchStatementTimeoutMs()), chashAllow, excludeSensitive);
    }

    /** As above with every fan-out knob explicit; a test seam. */
    public PerCollectionResult searchPerCollection(String tenant, String queryText,
                                                   List<String> collectionNames,
                                                   int perCollectionK, int limit,
                                                   Map<String, Double> thresholds,
                                                   Map<String, Object> where,
                                                   boolean includeSourceUri,
                                                   FanoutSettings settings) {
        return searchPerCollection(tenant, queryText, collectionNames, perCollectionK, limit, thresholds, where,
            includeSourceUri, false, settings);
    }

    /** As above with every fan-out knob explicit and the embeddings opt-in; a test seam. */
    public PerCollectionResult searchPerCollection(String tenant, String queryText,
                                                   List<String> collectionNames,
                                                   int perCollectionK, int limit,
                                                   Map<String, Double> thresholds,
                                                   Map<String, Object> where,
                                                   boolean includeSourceUri,
                                                   boolean includeEmbeddings,
                                                   FanoutSettings settings) {
        return searchPerCollection(tenant, queryText, collectionNames, perCollectionK, limit, thresholds, where,
            includeSourceUri, includeEmbeddings, false, settings);
    }

    /**
     * As above with every fan-out knob explicit, the embeddings opt-in and the lexical leg; a test seam.
     *
     * <p>nexus-tko2w: a {@code where} naming {@code section_title}, {@code section_type} or {@code
     * page_number} is answered per manifest occurrence ({@link ManifestLabelStage}). The fan-out runs with
     * the label keys removed and a wider per-collection K and global cut, and the stage then expands,
     * filters and cuts to the caller's {@code limit}, in the vector rows and in the lexical extras alike.
     */
    public PerCollectionResult searchPerCollection(String tenant, String queryText,
                                                   List<String> collectionNames,
                                                   int perCollectionK, int limit,
                                                   Map<String, Double> thresholds,
                                                   Map<String, Object> where,
                                                   boolean includeSourceUri,
                                                   boolean includeEmbeddings,
                                                   boolean lexical,
                                                   FanoutSettings settings) {
        return searchPerCollection(tenant, queryText, collectionNames, perCollectionK, limit, thresholds, where,
            includeSourceUri, includeEmbeddings, lexical, settings, null);
    }

    /** As above with the {@code chash_allow} restriction ({@code null} = none); see the overload without it. */
    public PerCollectionResult searchPerCollection(String tenant, String queryText,
                                                   List<String> collectionNames,
                                                   int perCollectionK, int limit,
                                                   Map<String, Double> thresholds,
                                                   Map<String, Object> where,
                                                   boolean includeSourceUri,
                                                   boolean includeEmbeddings,
                                                   boolean lexical,
                                                   FanoutSettings settings,
                                                   byte[][] chashAllow) {
        return searchPerCollection(tenant, queryText, collectionNames, perCollectionK, limit, thresholds, where,
            includeSourceUri, includeEmbeddings, lexical, settings, chashAllow, false);
    }

    /**
     * As above with {@code sensitivity=exclude} (nexus-rfvyy.7.3, RDR-243): every arm, the vector arm and the lexical
     * arm alike, drops a chunk with a live sensitive owner inside its own statement, so each collection's top-K is
     * filled from the rows that remain. Every row carries {@code sensitive}.
     */
    public PerCollectionResult searchPerCollection(String tenant, String queryText,
                                                   List<String> collectionNames,
                                                   int perCollectionK, int limit,
                                                   Map<String, Double> thresholds,
                                                   Map<String, Object> where,
                                                   boolean includeSourceUri,
                                                   boolean includeEmbeddings,
                                                   boolean lexical,
                                                   FanoutSettings settings,
                                                   byte[][] chashAllow,
                                                   boolean excludeSensitive) {
        return searchPerCollection(tenant, queryText, collectionNames, perCollectionK, limit, thresholds, where,
            includeSourceUri, includeEmbeddings, lexical, settings, chashAllow, excludeSensitive, null);
    }

    /**
     * As {@link #searchPerCollection} with the default fan-out knobs and RDR-134 Step 3's {@code topic_route}
     * ({@code null} = none: the search as it always was). The handler's entry.
     */
    public PerCollectionResult searchPerCollection(String tenant, String queryText,
                                                   List<String> collectionNames,
                                                   int perCollectionK, int limit,
                                                   Map<String, Double> thresholds,
                                                   Map<String, Object> where,
                                                   boolean includeSourceUri,
                                                   boolean includeEmbeddings,
                                                   boolean lexical,
                                                   byte[][] chashAllow,
                                                   boolean excludeSensitive,
                                                   TopicRoute topicRoute) {
        return searchPerCollection(tenant, queryText, collectionNames, perCollectionK, limit, thresholds, where,
            includeSourceUri, includeEmbeddings, lexical,
            new FanoutSettings(defaultFanoutParallelism(), defaultFanoutBudgetMs(),
                               PgSession.startupSearchStatementTimeoutMs()), chashAllow, excludeSensitive, topicRoute);
    }

    /**
     * As above with every fan-out knob explicit and the topic route (RDR-134 Step 3, nexus-7fku2.1.3).
     *
     * <p>A route that names a collection is applied per arm ({@link TopicRouteArm}): the collections it names are
     * searched through their kept topics when the collection's coverage allows, every other collection is searched
     * unscoped, and each {@code per_collection} entry reports {@link PerCollectionStat#routeStatus()}. A request with
     * {@code chash_allow} or a {@code where} is not routed at all (every collection reports {@code skipped}). A route
     * whose {@code collections} is present and empty is the search as it always was, with no status reported.
     */
    public PerCollectionResult searchPerCollection(String tenant, String queryText,
                                                   List<String> collectionNames,
                                                   int perCollectionK, int limit,
                                                   Map<String, Double> thresholds,
                                                   Map<String, Object> where,
                                                   boolean includeSourceUri,
                                                   boolean includeEmbeddings,
                                                   boolean lexical,
                                                   FanoutSettings settings,
                                                   byte[][] chashAllow,
                                                   boolean excludeSensitive,
                                                   TopicRoute topicRoute) {
        if (topicRoute != null && !topicRoute.reportsStatus()) {
            topicRoute = null;
        } else if (topicRoute != null && (chashAllow != null || (where != null && !where.isEmpty()))) {
            topicRoute = topicRoute.skipRequest();
        }
        var labelSplit = ManifestLabelStage.split(where);
        boolean validBounds = perCollectionK >= 1 && perCollectionK <= MAX_PER_COLLECTION_K
            && limit >= 1 && limit <= MAX_FANOUT_LIMIT;
        if (!labelSplit.active() || !validBounds) {
            // An out-of-range K or limit is refused by the fan-out itself, with its own wording.
            return searchPerCollectionUnlabelled(tenant, queryText, collectionNames, perCollectionK, limit,
                thresholds, where, includeSourceUri, includeEmbeddings, lexical, settings, false, null, chashAllow,
                excludeSensitive, topicRoute);
        }
        var wide = searchPerCollectionUnlabelled(tenant, queryText, collectionNames,
            Math.min(MAX_PER_COLLECTION_K, ManifestLabelStage.widen(perCollectionK)),
            Math.min(MAX_FANOUT_LIMIT, ManifestLabelStage.widen(limit)),
            thresholds, labelSplit.rest(), includeSourceUri, includeEmbeddings, lexical, settings, true,
            ManifestPushdown.of(labelSplit.labels()), chashAllow, excludeSensitive, topicRoute);
        var stage = labelStage();
        List<Map<String, Object>> rows = stage.apply(tenant, wide.rows(), labelSplit.labels(), limit);
        List<Map<String, Object>> lexicalRows = wide.lexicalRows().isEmpty()
            ? wide.lexicalRows()
            // nexus-6cmam: not "no cut". Each lexical hit expands to at most MAX_OWNERS_PER_HIT rows, so the extras
            // are bounded by the rows the lexical arm handed over times that, whatever the filter keeps.
            : stage.apply(tenant, wide.lexicalRows(), labelSplit.labels(),
                          ManifestLabelStage.expansionBound(wide.lexicalRows().size()));
        // Every id a lexical arm reports must still be in the response: drop the ones the filter removed.
        List<LexicalStat> lexicalStats = wide.lexical();
        if (!lexicalStats.isEmpty()) {
            // keyed by (collection, id): one chash can be a hit in two collections and be filtered out of only one
            Set<String> served = new HashSet<>();
            for (var row : rows) served.add(rowKey(String.valueOf(row.get("collection")), String.valueOf(row.get("id"))));
            for (var row : lexicalRows) {
                served.add(rowKey(String.valueOf(row.get("collection")), String.valueOf(row.get("id"))));
            }
            List<LexicalStat> kept = new ArrayList<>(lexicalStats.size());
            for (int i = 0; i < lexicalStats.size(); i++) {
                LexicalStat st = lexicalStats.get(i);
                String collection = wide.perCollection().get(i).collection();
                kept.add(new LexicalStat(st.count(),
                                         st.ids().stream().filter(id -> served.contains(rowKey(collection, id))).toList(),
                                         st.error(), st.errorKind()));
            }
            lexicalStats = kept;
        }
        return new PerCollectionResult(rows, wide.perCollection(), wide.tokens(), wide.skippedCollections(),
                                       wide.peakRetainedRows(), wide.embeddingDim(), lexicalRows, lexicalStats,
                                       wide.queryVector());
    }

    /** {@link #searchPerCollection} for a {@code where} that carries none of the manifest-answered label keys. */
    private PerCollectionResult searchPerCollectionUnlabelled(String tenant, String queryText,
                                                              List<String> collectionNames,
                                                              int perCollectionK, int limit,
                                                              Map<String, Double> thresholds,
                                                              Map<String, Object> where,
                                                              boolean includeSourceUri,
                                                              boolean includeEmbeddings,
                                                              boolean lexical,
                                                              FanoutSettings settings,
                                                              boolean labelStageFollows,
                                                              ManifestPushdown.Plan manifest,
                                                              byte[][] chashAllow,
                                                              boolean excludeSensitive,
                                                              TopicRoute topicRoute) {
        final int parallelism = settings.parallelism();
        final long fanoutBudgetMs = settings.fanoutBudgetMs();
        final int searchBoundMs = settings.searchBoundMs();
        long startNanos = System.nanoTime();
        if (collectionNames == null || collectionNames.isEmpty()) {
            throw new IllegalArgumentException("field 'collections' must name at least one collection");
        }
        List<String> requested = new ArrayList<>(new LinkedHashSet<>(collectionNames));
        if (requested.size() > MAX_FANOUT_COLLECTIONS) {
            throw new IllegalArgumentException("at most " + MAX_FANOUT_COLLECTIONS
                + " collections per request, got " + requested.size());
        }
        if (perCollectionK < 1 || perCollectionK > MAX_PER_COLLECTION_K) {
            throw new IllegalArgumentException("per_collection_k must be in 1.." + MAX_PER_COLLECTION_K
                + ", got " + perCollectionK);
        }
        if (limit < 1 || limit > MAX_FANOUT_LIMIT) {
            throw new IllegalArgumentException("limit must be in 1.." + MAX_FANOUT_LIMIT + ", got " + limit);
        }
        Map<String, Double> thresholdMap = thresholds == null ? Map.of() : thresholds;
        for (String key : thresholdMap.keySet()) {
            if (!requested.contains(key)) {
                throw new IllegalArgumentException("thresholds names '" + key
                    + "', which is not in collections");
            }
        }
        List<String> skipped = new ArrayList<>();
        List<String> cols = registeredSurvivors(tenant, requested, "searchPerCollection", skipped);
        final String model = requireHomogeneousModel(tenant, cols);
        // RDR-229 P3.5c: gate 3 is read once for the request, and every label resolved to its id in one read. Each arm then
        // calls the id twin with its own ONE id (so a per-collection id index proves), as the name arm calls the name function
        // with its one name. The shared lexical probe takes all the ids, as the name probe takes all the names.
        final CollectionSelector allSel = IdOnly.selector(tenantScope, tenant, cols);
        WherePlan wherePlan = planWhere(where).withManifest(manifest).withExcludeSensitive(excludeSensitive);

        // Embed ONCE, before any arm borrows a connection (embed-before-borrow). The vector's width
        // is the reference each collection's dispatch dimension is checked against.
        long embedStartNanos = System.nanoTime();
        EmbedResult embed = embedQueryRaw(tenant, cols.get(0), queryText);
        final long queryEmbedMs = (System.nanoTime() - embedStartNanos) / 1_000_000L;
        float[] qv = embed.embeddings().get(0);
        Vector queryVec = Vector.of(qv);
        int queryDim = qv.length;

        // Captured here, on the request thread: the arms never read RequestContext.
        final long requestDeadlineNanos = RequestDeadlineProbe.currentDeadlineNanos();
        final long fanoutDeadlineNanos = startNanos + fanoutBudgetMs * 1_000_000L;
        if (RequestDeadlineProbe.expired(requestDeadlineNanos, System.nanoTime())) {
            throw new RequestDeadlineExceededException(
                "request budget spent before the per-collection search could start",
                RequestDeadlineExceededException.DEFAULT_RETRY_AFTER_SECONDS);
        }

        int n = cols.size();
        FanoutMerger merger = new FanoutMerger(n, limit);
        // RDR-134 Step 3: a route that names collections reports a status on every one, and routes the ones it names.
        final TopicRouteArm topicArm = topicRoute == null ? null : new TopicRouteArm(tenantScope, gate3);
        if (topicArm != null) {
            merger.reportRoute();
        }
        int[] dims = new int[n];
        List<Integer> runnable = new ArrayList<>(n);
        for (int i = 0; i < n; i++) {
            dims[i] = dimForCollection(tenant, cols.get(i));
            if (dims[i] != queryDim) {
                // Same wording as embedQuery's single-collection dimension check, which the
                // client's stale-orphan classification (nexus-9tsdf) reads.
                merger.error(i, cols.get(i), ArmErrorKind.DIMENSION_MISMATCH,
                    "query embedder produced a " + queryDim
                    + "-dim vector but the collection dispatches to embedding_" + dims[i]);
            } else if (dims[i] != 384 && dims[i] != 768 && dims[i] != 1024) {
                merger.error(i, cols.get(i), ArmErrorKind.UNSUPPORTED_DIMENSION, "unsupported dim " + dims[i]);
            } else {
                runnable.add(i);
            }
        }

        // nexus-xd2rc: with the lexical leg every runnable collection is two tasks, its vector arm and its
        // lexical arm, drawn from one queue through the same workers and the same arm gate.
        // nexus-bbtc2: the lexical arms' text-gate probe runs ONCE for every runnable collection, as the queue's first task
        // (so it overlaps the vector arms), and each lexical arm ranks from its answer. A single collection gains nothing
        // from it, and a chash_allow request has no probe at all.
        final boolean shareProbe = lexical && chashAllow == null && settings.sharedLexicalProbe() && runnable.size() >= 2;
        final SharedLexicalProbe share = shareProbe ? new SharedLexicalProbe() : null;
        List<ArmTask> tasks = new ArrayList<>(lexical ? runnable.size() * 2 + 1 : runnable.size());
        if (shareProbe) {
            tasks.add(ArmTask.sharedProbe());
        }
        for (int i : runnable) {
            tasks.add(new ArmTask(i, false));
        }
        if (lexical) {
            for (int i : runnable) {
                tasks.add(new ArmTask(i, true));
            }
        }
        // The gate text is bound raw (plainto_tsquery, trgm <%), so it is stripped of NUL as hybridSearch does.
        final String gateText = stripNul(queryText);
        LexicalLeg lexicalLeg = new LexicalLeg(n);
        int workers = Math.max(1, Math.min(Math.min(parallelism, tenantScope.poolSize()), tasks.size()));
        Semaphore armGate = tenantScope.fanoutArmGate(
            fanoutArmPermits(System.getenv(FANOUT_ARM_PERMITS_ENV), tenantScope.poolSize()));
        AtomicReference<Throwable> failure = new AtomicReference<>();
        long[] armNanos = new long[n];
        long[] lexicalArmNanos = new long[n];
        ArmPhases[] armPhases = new ArmPhases[n];
        if (!tasks.isEmpty()) {
            ArmWorkerLoop.run(workers, tasks.size(), fanoutDeadlineNanos, failure, slot -> {
                ArmTask task = tasks.get(slot);
                if (task.probe()) {
                    LexicalGateProbe.runShared(tenantScope, share, tenant, model, dims[runnable.get(0)], gateText,
                        allSel.restrictedTo(runnable.stream().map(cols::get).toList()), wherePlan,
                        settings.selectiveGateMax(), settings.probeWorkers(), requestDeadlineNanos,
                        fanoutDeadlineNanos, searchBoundMs, armGate);
                    return;
                }
                int i = task.slot();
                String col = cols.get(i);
                ArmRun run = new ArmRun();
                long armStart = System.nanoTime();
                if (task.lexical()) {
                    try {
                        lexicalLeg.accept(i, runLexicalArm(tenant, model, col, allSel.only(col), dims[i], queryVec,
                            gateText, wherePlan, perCollectionK, requestDeadlineNanos,
                            fanoutDeadlineNanos, searchBoundMs, armGate, run, chashAllow,
                            settings.selectiveGateMax(), share));
                    } catch (Throwable t) {
                        settleArmFailure(t, col, run, fanoutBudgetMs,
                                         (kind, text) -> lexicalLeg.error(i, kind, text), failure);
                    } finally {
                        lexicalArmNanos[i] = System.nanoTime() - armStart;
                    }
                    return;
                }
                try {
                    List<Candidate> rows = null;
                    if (topicArm != null) {
                        if (topicRoute.routes(col) && !isCodeCollection(tenant, col)) {
                            var attempt = topicArm.attempt(tenant, model, col, dims[i], qv, queryVec,
                                perCollectionK, excludeSensitive, topicRoute, requestDeadlineNanos,
                                fanoutDeadlineNanos, searchBoundMs, armGate, run);
                            merger.route(i, attempt);
                            rows = attempt.rows();
                        } else {
                            merger.route(i, TopicRouteArm.Attempt.SKIPPED);
                        }
                    }
                    if (rows == null) {
                        rows = runArm(tenant, model, col, allSel.only(col), dims[i], queryVec, wherePlan,
                                      perCollectionK, requestDeadlineNanos,
                                      fanoutDeadlineNanos, searchBoundMs, armGate, run,
                                      chashAllow, PartitionedSearch.Route.ROUTER, pciIndexes);
                    }
                    merger.accept(i, col, thresholdMap.get(col), rows);
                } catch (Throwable t) {
                    settleArmFailure(t, col, run, fanoutBudgetMs,
                                     (kind, text) -> merger.error(i, col, kind, text), failure);
                } finally {
                    armNanos[i] = System.nanoTime() - armStart;
                    armPhases[i] = run.phases;
                }
            });
        }
        Throwable failed = failure.get();
        if (failed != null) {
            throw SearchFanoutFailures.of(failed);
        }
        // Arms the budget stopped from launching: reported per collection, never silently empty.
        for (int slot : runnable) {
            if (!merger.isSettled(slot)) {
                merger.error(slot, cols.get(slot), ArmErrorKind.FANOUT_BUDGET_EXHAUSTED,
                    "fan-out budget of " + fanoutBudgetMs + " ms was spent before this collection's search started");
            }
            if (lexical && !lexicalLeg.isSettled(slot)) {
                lexicalLeg.error(slot, ArmErrorKind.FANOUT_BUDGET_EXHAUSTED,
                    "fan-out budget of " + fanoutBudgetMs + " ms was spent before this collection's lexical "
                    + "search started");
            }
        }

        List<Candidate> survivors = merger.drainBestFirst();
        List<Map<String, Object>> rows = rowsOf(survivors);
        if (topicArm != null) {
            // the topic function returns no metadata: put it on the routed survivors before enrichment reads the row
            topicArm.attachMetadata(tenant, model, queryDim, rows, merger.routedCollections(), searchBoundMs,
                                    requestDeadlineNanos);
        }
        List<PerCollectionStat> stats = merger.stats();
        List<Map<String, Object>> lexicalRows = List.of();
        List<LexicalStat> lexicalStats = List.of();
        if (lexical) {
            LexicalLeg.Union union = lexicalLeg.union(stats, survivors);
            lexicalRows = rowsOf(union.extras());
            lexicalStats = union.stats();
        }
        // Enrichment and the embedding fill run once over every row the response carries.
        List<Map<String, Object>> served = lexicalRows.isEmpty() ? rows : new ArrayList<>(rows);
        if (!lexicalRows.isEmpty()) {
            served.addAll(lexicalRows);
        }
        long enrichStartNanos = System.nanoTime();
        List<String> racedFromServed = enrichSearchRows(tenant, served, includeSourceUri, labelStageFollows,
                                                        excludeSensitive);
        if (excludeSensitive) {
            // served IS rows when the lexical leg added nothing, so the lookup dropped from rows in place and its
            // return (racedFromServed) is the only record of it; when the leg added rows served is a copy, and the
            // rows the response carries are dropped here by the flag the lookup put on the shared row maps
            Set<String> raced = new HashSet<>(racedFromServed);
            raced.addAll(dropSensitiveRows(rows));
            raced.addAll(dropSensitiveRows(lexicalRows));
            if (!raced.isEmpty() && !lexicalStats.isEmpty()) {
                lexicalStats = withoutRacedIds(stats, lexicalStats, raced);
            }
        }
        final long enrichMs = (System.nanoTime() - enrichStartNanos) / 1_000_000L;
        long fillStartNanos = System.nanoTime();
        if (includeEmbeddings) {
            // The fill enriches results that are already finished: a failure in it (a DB error, a
            // statement timeout) costs the vectors, never the rows. The client fetches by id any row
            // that arrives without embedding_b64 (nexus-92q1p review M2).
            try {
                attachEmbeddings(tenant, model, queryDim, served);
            } catch (RuntimeException e) {
                for (Map<String, Object> row : served) {
                    row.remove(EMBEDDING_ROW_KEY);
                }
                log.warn("event=search_per_collection_embedding_fill_failed rows={} error_class={} error={}",
                         served.size(), e.getClass().getSimpleName(), e.getMessage());
            }
        }
        final long embeddingFillMs = includeEmbeddings ? (System.nanoTime() - fillStartNanos) / 1_000_000L : 0L;
        long fanoutMs = (System.nanoTime() - startNanos) / 1_000_000L;
        long slowestArmMs = 0L;
        long sumArmMs = 0L;
        ArmPhaseTotals phaseTotals = new ArmPhaseTotals();
        List<ArmStatement> armStatements = new ArrayList<>(runnable.size());
        for (int slot : runnable) {
            long ms = armNanos[slot] / 1_000_000L;
            slowestArmMs = Math.max(slowestArmMs, ms);
            sumArmMs += ms;
            ArmPhases p = armPhases[slot];
            if (p != null) {
                phaseTotals.add(p, armNanos[slot]);
                armStatements.add(new ArmStatement(cols.get(slot), p.exact, p.efSearch, p.statementNanos,
                                                 p.completed));
            }
            if (log.isDebugEnabled()) {
                PerCollectionStat s = stats.get(slot);
                log.debug("event=search_per_collection_arm collection={} arm_ms={} raw_count={} error_kind={} "
                          + "permit_wait_ms={} setup_ms={} probe_ms={} statement_ms={} route={} ef_search={} "
                          + "probed_rows={}",
                          cols.get(slot), ms, s.rawCount(), s.errorKind() == null ? null : s.errorKind().wire(),
                          p == null ? -1 : p.permitWaitNanos / 1_000_000L, p == null ? -1 : p.setupNanos / 1_000_000L,
                          p == null ? -1 : p.probeNanos / 1_000_000L, p == null ? -1 : p.statementNanos / 1_000_000L,
                          p == null ? null : (p.exact ? "exact" : "hnsw"), p == null ? -1 : p.efSearch,
                          p == null ? -1 : p.probedRows);
            }
        }
        // RDR-226 Phase 0 (2026-10-09): where the arm time goes, summed over the request's arms.
        log.info("event=search_per_collection_arm_phases arms={} sum_arm_ms={} sum_permit_wait_ms={} "
                 + "sum_setup_ms={} sum_probe_ms={} sum_statement_ms={} sum_other_ms={} max_permit_wait_ms={} "
                 + "max_setup_ms={} max_probe_ms={} max_statement_ms={} exact_arms={} hnsw_arms={} "
                 + "ef1000_arms={} top_statements={} sum_hnsw_statement_ms={} max_hnsw_statement_ms={}",
                 phaseTotals.arms, sumArmMs, phaseTotals.permitWaitNanos / 1_000_000L,
                 phaseTotals.setupNanos / 1_000_000L, phaseTotals.probeNanos / 1_000_000L,
                 phaseTotals.statementNanos / 1_000_000L, phaseTotals.otherNanos / 1_000_000L,
                 phaseTotals.maxPermitWaitNanos / 1_000_000L, phaseTotals.maxSetupNanos / 1_000_000L,
                 phaseTotals.maxProbeNanos / 1_000_000L, phaseTotals.maxStatementNanos / 1_000_000L,
                 phaseTotals.exactArms, phaseTotals.arms - phaseTotals.exactArms, phaseTotals.ef1000Arms,
                 topStatements(armStatements, TOP_STATEMENTS), phaseTotals.hnswStatementNanos / 1_000_000L,
                 phaseTotals.maxHnswStatementNanos / 1_000_000L);
        log.info("event=search_per_collection collections={} arms={} workers={} per_collection_k={} limit={} "
                 + "rows={} peak_retained_rows={} isolated_errors={} budget_exhausted={} statement_timeouts={} "
                 + "skipped={} fanout_ms={} slowest_arm_ms={} sum_arm_ms={} budget_ms={} query_embed_ms={} "
                 + "enrich_ms={} include_embeddings={} embedding_fill_ms={}",
                 n, runnable.size(), workers, perCollectionK, limit, rows.size(), merger.peakRetained(),
                 stats.stream().filter(s -> s.error() != null).count(),
                 stats.stream().filter(s -> s.errorKind() == ArmErrorKind.FANOUT_BUDGET_EXHAUSTED).count(),
                 stats.stream().filter(s -> s.errorKind() == ArmErrorKind.STATEMENT_TIMEOUT).count(),
                 skipped.size(), fanoutMs, slowestArmMs, sumArmMs, fanoutBudgetMs, queryEmbedMs, enrichMs,
                 includeEmbeddings, embeddingFillMs);
        if (lexical) {
            long slowestLexicalMs = 0L;
            long sumLexicalMs = 0L;
            for (int slot : runnable) {
                long ms = lexicalArmNanos[slot] / 1_000_000L;
                slowestLexicalMs = Math.max(slowestLexicalMs, ms);
                sumLexicalMs += ms;
            }
            // slowest_arm_ms and sum_arm_ms are each lexical arm's whole time, so they include its wait for the shared
            // probe's answer (an arm that waited 3 s for it shows 3 s here, however fast its own rank was).
            // shared_probe is off (not shared), not_started (shared, but the probe task never ran), per_collection or
            // fallback; shared_dense is the number of collections the probe found dense (HNSW-first).
            // probe_workers is the max_parallel_workers_per_gather the shared probe's statement ran with (0 is serial),
            // or none when no shared probe ran (sharing off, one collection, chash_allow, or the probe task never ran).
            log.info("event=search_per_collection_lexical arms={} lexical_rows={} extra_rows={} errors={} "
                     + "slowest_arm_ms={} sum_arm_ms={} shared_probe={} shared_probe_ms={} shared_dense={} "
                     + "probe_workers={}",
                     runnable.size(), lexicalStats.stream().mapToInt(LexicalStat::count).sum(), lexicalRows.size(),
                     lexicalStats.stream().filter(s -> s.error() != null).count(), slowestLexicalMs, sumLexicalMs,
                     share == null ? "off" : share.label(),
                     share == null ? 0L : share.probeMillis(), share == null ? 0 : share.denseCount(),
                     probeWorkersWord(share, settings.probeWorkers()));
        }
        return new PerCollectionResult(rows, stats, embed.tokens(), skipped, merger.peakRetained(),
                                       includeEmbeddings ? queryDim : 0, lexicalRows, lexicalStats,
                                       ringVector(model, qv, stats));
    }

    /**
     * nexus-4lnn1.1.3 (RDR-230): the vector and the arm it may enter the recall canary's query ring of. A request
     * that searched one collection admits to it if its arm answered (an arm that failed may have had a vector of
     * the wrong width). A fan-out admits to the arm that returned the nearest row, by the arm's smallest RAW distance
     * (before its threshold), so the choice does not move with a client's cut. A routed arm (RDR-134 Step 3) is left out of
     * that choice: its nearest row is the nearest of its topic subset.
     */
    private static QueryVector ringVector(String model, float[] vector, List<PerCollectionStat> stats) {
        if (stats.size() == 1) {
            PerCollectionStat only = stats.get(0);
            return only.errorKind() == null ? QueryVector.alone(model, vector, only.collection())
                                            : new QueryVector(model, vector, null);
        }
        List<String> names = new ArrayList<>(stats.size());
        List<Double> distances = new ArrayList<>(stats.size());
        for (PerCollectionStat st : stats) {
            names.add(st.collection());
            // a routed arm's nearest row is the nearest of its topic subset, not of the collection: it must not
            // outrank an arm that searched everything (RDR-134 Step 3), so it does not take part in the choice
            distances.add(st.errorKind() == null && !TopicRoute.Status.ROUTED.wire().equals(st.routeStatus())
                ? st.minRawDistance() : null);
        }
        return QueryVector.nearestOf(model, vector, names, distances);
    }

    /** Row key of a survivor's stored vector: base64 of its little-endian float32 components. */
    public static final String EMBEDDING_ROW_KEY = "embedding_b64";

    /** Wire name of the {@link #EMBEDDING_ROW_KEY} encoding, echoed beside the vector width. */
    public static final String EMBEDDING_ENCODING = "f32-le-b64";

    /**
     * Fill each surviving row of a fan-out with its stored vector ({@code include_embeddings}, nexus-92q1p).
     *
     * <p>Why here and not in the arms: the vector-ranked arm statements stay exactly as they were (no extra
     * column to detoast for the rows the merge then discards, no change to their serving settings), and the
     * vectors are read once for the at most {@code limit} rows that survived. ONE statement for the whole
     * request: {@code embedding_model} and {@code tenant_id} are named, so it plans to the one
     * (model, tenant) leaf ({@link #getEmbeddingsQuery}'s shape, RDR-225), and {@code collection IN (...)}
     * with {@code chash IN (...)} brings back each survivor plus, at most, a row of the same chash in another
     * collection of the request, which is dropped by the (collection, chash) key below. Every collection of
     * the request has one model (enforced above), so one leaf and one width.
     *
     * <p>A survivor with no vector here (deleted or tombstoned since the search statement, or a
     * foreign-width row) keeps no {@code embedding_b64}: the field is absent, never an empty string, and the
     * caller fetches that row by id.
     */
    private void attachEmbeddings(String tenant, String model, int dim, List<Map<String, Object>> rows) {
        if (rows.isEmpty()) return;
        Set<String> colls = new LinkedHashSet<>();
        Set<String> chashes = new LinkedHashSet<>();
        Set<String> wanted = new HashSet<>();
        for (Map<String, Object> row : rows) {
            String c = (String) row.get("collection");
            String h = (String) row.get("chash");
            colls.add(c);
            chashes.add(h);
            wanted.add(c + "\u0000" + h);
        }
        DimTables.ChunkTable ch = DimTables.CHUNKS.get(dim);
        // RDR-229 P3.5c: gate 3 read once. From it the chunk rows are found by the registry id of the labels the search rows
        // carry, and keyed by the registry label of the row's id (the row's own name is stale after a one-row rename).
        final boolean byId = true;
        var found = tenantScope.withTenant(tenant, ctx ->
            ctx.select(CollectionSelector.labelOf(ch.tenantId(), ch.collectionId()),
                       ch.chash(), ch.embedding())
               .from(ch.table())
               .where(ch.embeddingModel().eq(model))
               .and(ch.tenantId().eq(tenant))
               .and(IdOnly.collectionIn(tenant, ch.collectionId(), colls))
               .and(ch.chash().in(chashes))
               .and(ch.embedding().isNotNull())
               .and(liveChunksCondition(ctx, ch))
               .fetch());
        Map<String, String> encoded = new HashMap<>(found.size() * 2);
        for (var rec : found) {
            String key = rec.value1() + "\u0000" + rec.value2();
            if (wanted.contains(key) && rec.value3() != null) {
                encoded.put(key, encodeEmbedding(rec.value3().floats()));
            }
        }
        for (Map<String, Object> row : rows) {
            String b64 = encoded.get(row.get("collection") + "\u0000" + row.get("chash"));
            if (b64 != null) {
                row.put(EMBEDDING_ROW_KEY, b64);
            }
        }
    }

    /** Base64 of {@code floats} as little-endian IEEE 754 binary32, four bytes per component. */
    static String encodeEmbedding(float[] floats) {
        java.nio.ByteBuffer buf = java.nio.ByteBuffer.allocate(floats.length * Float.BYTES)
            .order(java.nio.ByteOrder.LITTLE_ENDIAN);
        buf.asFloatBuffer().put(floats);
        return java.util.Base64.getEncoder().encodeToString(buf.array());
    }

    /**
     * Decide what an arm's failure means: isolate it to its collection, or make it the request's
     * failure. A statement timeout is isolated when the SEARCH bound set it
     * ({@link ArmErrorKind#STATEMENT_TIMEOUT}) or the FAN-OUT budget did
     * ({@link ArmErrorKind#FANOUT_BUDGET_EXHAUSTED}); when the REQUEST budget's bound cancelled it,
     * the request itself is out of time and the whole request fails with the deadline shape.
     */
    private static void settleArmFailure(Throwable t, String collection, ArmRun run,
                                         long fanoutBudgetMs, ArmErrorSink sink,
                                         AtomicReference<Throwable> failure) {
        for (Throwable c = t, last = null; c != null && c != last; last = c, c = c.getCause()) {
            if (c instanceof FanoutBudgetSpentException spent) {
                sink.error(ArmErrorKind.FANOUT_BUDGET_EXHAUSTED,
                    "fan-out budget of " + fanoutBudgetMs + " ms was spent before this collection's search "
                    + "finished (" + spent.getMessage() + ")");
                return;
            }
        }
        if ("57014".equals(firstSqlState(t))) {
            switch (run.limiter) {
                case SEARCH -> sink.error(ArmErrorKind.STATEMENT_TIMEOUT,
                    "search statement for collection '" + collection + "' exceeded its " + run.boundMs
                    + " ms bound (statement timeout, SQLSTATE 57014)");
                case FANOUT -> sink.error(ArmErrorKind.FANOUT_BUDGET_EXHAUSTED,
                    "fan-out budget of " + fanoutBudgetMs + " ms ran out while collection '" + collection
                    + "' was searching (its statement was bounded to " + run.boundMs + " ms)");
                case REQUEST -> failure.compareAndSet(null, new RequestDeadlineExceededException(
                    "request budget expired during the search statement for collection '" + collection + "'",
                    RequestDeadlineExceededException.DEFAULT_RETRY_AFTER_SECONDS));
            }
            return;
        }
        failure.compareAndSet(null, t);
    }

    /** The first SQLSTATE found walking a cause chain, or {@code null}. */
    static String firstSqlState(Throwable t) {
        int depth = 0;
        for (Throwable c = t; c != null && depth < 32; c = c.getCause(), depth++) {
            if (c instanceof java.sql.SQLException sql && sql.getSQLState() != null) {
                return sql.getSQLState();
            }
        }
        return null;
    }

    /**
     * One fan-out arm: today's single-collection {@code plain_search_<dim>} statement for
     * {@code collection}. Runs on a worker thread; everything it needs arrives as an argument.
     *
     * <p>It first takes a slot from the cross-request {@code armGate}, waiting no longer than the
     * fan-out or request budget allows; only then does it ask {@code withTenant} for an admission
     * permit and a connection, so a waiting arm holds neither. The statement bound is computed
     * inside the transaction, at the moment it is set, and recomputed before an exact re-run.
     */
    private List<Candidate> runArm(String tenant, String model, String collection, CollectionSelector sel, int dim,
                                   Vector queryVec,
                                   WherePlan wherePlan, int k, long requestDeadlineNanos,
                                   long fanoutDeadlineNanos, int searchBoundMs, Semaphore armGate,
                                   ArmRun run, byte[][] chashAllow, PartitionedSearch.Route route, PciIndexSet armIndexes) {
        org.jooq.Table<?> fn = chashAllow == null
            ? plainSearchFn(dim, queryVec, sel, wherePlan, k, model, tenant)
            : chashAllowedSearchFn(dim, queryVec, chashAllow, sel, wherePlan, k, model, tenant);
        long permitStartNanos = System.nanoTime();
        acquireArmSlot(armGate, requestDeadlineNanos, fanoutDeadlineNanos);
        run.phases.permitWaitNanos = System.nanoTime() - permitStartNanos;
        try {
            return plainSearchCandidates(runPlainSearchStatement(tenant, model, fn, dim, sel, k, () -> {
                ArmBound bound = armBound(requestDeadlineNanos, fanoutDeadlineNanos, System.nanoTime(),
                                          searchBoundMs);
                run.limiter = bound.limiter();
                run.boundMs = bound.timeoutMs();
                return bound.timeoutMs();
            }, true, run.phases, chashAllow != null || route == PartitionedSearch.Route.EXACT,
                chashAllow == null && wherePlan.manifest() != null ? wherePlan : null, null,
                route == PartitionedSearch.Route.HNSW, null, armIndexes));
        } finally {
            armGate.release();
        }
    }

    /**
     * One lexical arm (nexus-xd2rc): {@link #hybridSearch}'s text-gated statements for {@code collection},
     * top-{@code k} by vector distance among the rows the text gate admits, under the same arm gate and
     * the same three-way statement bound as {@link #runArm}. The query vector is the request's one
     * embedding; nothing here embeds again. The rows have the plain-search shape, so they become
     * {@link Candidate}s the same way.
     */
    private List<Candidate> runLexicalArm(String tenant, String model, String collection, CollectionSelector sel, int dim,
                                          Vector queryVec,
                                          String gateText, WherePlan wherePlan, int k, long requestDeadlineNanos,
                                          long fanoutDeadlineNanos, int searchBoundMs, Semaphore armGate,
                                          ArmRun run, byte[][] chashAllow, int selectiveGateMax,
                                          SharedLexicalProbe share) {
        // nexus-bbtc2: what the request's shared probe says this collection's arm does. It waits, holding no arm slot
        // and no connection, for at most the nearer budget; no answer in time means the arm's own probe, which then
        // meets the same budget itself.
        SharedLexicalProbe.ArmPlan plan = new SharedLexicalProbe.OwnProbe();
        if (share != null) {
            long waitUntil = requestDeadlineNanos == RequestDeadlineProbe.NONE
                ? fanoutDeadlineNanos : Math.min(fanoutDeadlineNanos, requestDeadlineNanos);
            plan = share.planFor(share.await(waitUntil), collection);
        }
        if (plan instanceof SharedLexicalProbe.RankChashes none && none.chashes().length == 0) {
            // The gate admitted no row of this collection: its own probe would return none and rank an empty set.
            return List.of();
        }
        acquireArmSlot(armGate, requestDeadlineNanos, fanoutDeadlineNanos);
        try {
            // The gate probe, the rank and an exact re-run are separate statements; each is bounded by
            // what remains of the three budgets when it starts, as runArm's statement and re-run are.
            java.util.function.IntSupplier bound = () -> {
                ArmBound b = armBound(requestDeadlineNanos, fanoutDeadlineNanos, System.nanoTime(), searchBoundMs);
                run.limiter = b.limiter();
                run.boundMs = b.timeoutMs();
                return b.timeoutMs();
            };
            final SharedLexicalProbe.ArmPlan armPlan = plan;
            return plainSearchCandidates(tenantScope.withTenant(tenant, ctx ->
                hybridRank(ctx, dim, queryVec, gateText, sel, wherePlan, k, selectiveGateMax, model, tenant,
                           bound, true, chashAllow, armPlan)));
        } finally {
            armGate.release();
        }
    }

    /**
     * Take one arm slot, waiting at most until the nearer of the fan-out and request budgets. On
     * timeout the request budget wins (whole-request deadline), else the fan-out budget (isolated).
     */
    static void acquireArmSlot(Semaphore armGate, long requestDeadlineNanos, long fanoutDeadlineNanos) {
        long now = System.nanoTime();
        long waitNanos = fanoutDeadlineNanos - now;
        boolean requestIsNearer = false;
        if (requestDeadlineNanos != RequestDeadlineProbe.NONE) {
            long requestRemaining = requestDeadlineNanos - now;
            if (requestRemaining <= waitNanos) {
                waitNanos = requestRemaining;
                requestIsNearer = true;
            }
        }
        try {
            if (waitNanos > 0L && armGate.tryAcquire(waitNanos, TimeUnit.NANOSECONDS)) {
                return;
            }
        } catch (InterruptedException ie) {
            Thread.currentThread().interrupt();
            throw new RuntimeException("interrupted awaiting a search fan-out arm slot", ie);
        }
        if (requestIsNearer) {
            throw new RequestDeadlineExceededException(
                "request budget spent waiting for a search fan-out arm slot",
                RequestDeadlineExceededException.DEFAULT_RETRY_AFTER_SECONDS);
        }
        throw new FanoutBudgetSpentException("fan-out budget spent waiting for a search fan-out arm slot");
    }

    /**
     * Gate-selectivity cutoff for {@link #hybridSearch} plan dispatch (nexus-lcogi). At or
     * below this many text-gate matches the gate is materialized first and ranked by exact
     * distance (bounds materialization at ~{@code SELECTIVE_GATE_MAX × 4 KB} of embeddings);
     * above it, the HNSW-first plan is kept (a dense gate is found within the scan budget).
     * Heuristic — superseded by the RDR-156 P5.2 unified selectivity-aware RRF plan.
     */
    static final int SELECTIVE_GATE_MAX = 5000;

    /**
     * Longest gate text, in whitespace-separated words, whose text gate still includes the trigram half
     * (nexus-seo4k; Sam's choice, ask linda/lexical-trigram-scope option 1). Above it {@link #hybridRank} sets the
     * transaction-local GUC {@link #LEXICAL_TRGM_GUC} to {@code off}, and {@code nexus.text_gate_probe_<dim>}
     * (vectors-057) gates on the FTS half alone: for a sentence-length question the trigram GIN bitmap passed nothing
     * on 35 of 35 measured questions and cost 20 to 30 times the FTS half. Known loss: above this length a row only
     * the trigram half would pass is no longer returned (a pasted passage with an edit, an identifier inside a longer
     * sentence, a code window the english stemmer tokenises differently). At or below it the trigram half stays,
     * except that a one-token text matches by substring in its place ({@link #LEXICAL_TRGM_SUBSTRING}).
     */
    public static final int LEXICAL_TRGM_MAX_WORDS = 8;

    /**
     * The gate's switch (vectors-057, vectors-058). The probe reads all three values: {@code off} skips the trigram
     * half, {@code substring} replaces it with a substring match of the gate text (ILIKE, so case-folded), unset or
     * anything else keeps word_similarity. The row-gating functions (HNSW-first, the chash_allow rank, the manifest
     * paths) read {@code substring} only and keep word_similarity under {@code off}, as vectors-057 left them.
     */
    public static final String LEXICAL_TRGM_GUC = "nexus.lexical_trgm";

    /** {@link #LEXICAL_TRGM_GUC} value for a gate text of more than {@link #LEXICAL_TRGM_MAX_WORDS} words. */
    public static final String LEXICAL_TRGM_OFF = "off";

    /**
     * {@link #LEXICAL_TRGM_GUC} value for a one-token gate text (nexus-bbtc2; Sam's choice, ask
     * linda/short-lexical-trigram option 1). For one token the trigram half mostly admitted fuzzy neighbours, not rows
     * holding the token (5 of 5,731 added rows over 20 identifiers), at about 0.13 ms of word_similarity per candidate:
     * 19-23 s for an identifier on the live corpus. Known loss: a row that only resembles the token (a fuzzy neighbour,
     * or the right identifier under a typo in the query) is no longer returned; every row containing the token is.
     */
    public static final String LEXICAL_TRGM_SUBSTRING = "substring";

    /** {@link #LEXICAL_TRGM_GUC} value that keeps the word_similarity trigram half (2 to 8 words). */
    public static final String LEXICAL_TRGM_ON = "on";

    /**
     * The {@link #LEXICAL_TRGM_GUC} value for {@code gateText}: {@link #LEXICAL_TRGM_OFF} when {@link #skipsTrigramGate}
     * holds, {@link #LEXICAL_TRGM_SUBSTRING} when the stripped text is one token, else {@link #LEXICAL_TRGM_ON}. One
     * token means no whitespace of any kind inside: ASCII, Unicode spaces (NBSP, the ideographic space) and line
     * separators all split, so a query separated by any of them keeps the trigram half as before. A null or blank text
     * keeps {@link #LEXICAL_TRGM_ON}.
     */
    public static String lexicalTrgmMode(String gateText) {
        if (skipsTrigramGate(gateText)) return LEXICAL_TRGM_OFF;
        if (gateText == null) return LEXICAL_TRGM_ON;
        String t = gateText.strip();
        if (t.isEmpty()) return LEXICAL_TRGM_ON;
        return t.codePoints().anyMatch(c -> Character.isWhitespace(c) || Character.isSpaceChar(c))
            ? LEXICAL_TRGM_ON : LEXICAL_TRGM_SUBSTRING;
    }

    /**
     * True when {@code gateText} is longer than {@link #LEXICAL_TRGM_MAX_WORDS} whitespace-separated words. Words split on
     * ASCII whitespace ({@code \\s+}), so a CJK or NBSP-separated query counts as fewer words and keeps the trigram half
     * here. {@link #lexicalTrgmMode} splits on every kind of whitespace, so an NBSP-separated query is not one token
     * there either, while a space-less CJK sentence is one token and matches by substring.
     */
    public static boolean skipsTrigramGate(String gateText) {
        if (gateText == null) return false;
        String t = gateText.strip();
        if (t.isEmpty()) return false;
        return t.split("\\s+").length > LEXICAL_TRGM_MAX_WORDS;
    }

    /**
     * RDR-155 Phase 3 - hybrid search: text signals ({@code tsvector} FTS + {@code pg_trgm}
     * trigram similarity) gate the candidate set, vector cosine distance ranks it, fused in
     * ONE query against the dispatched {@code chunks_<dim>} table. Replaces the engine's
     * legacy FTS5 + Chroma two-path fusion.
     *
     * <p>Implemented by P3.2 (bead nexus-eap5l) against the locked P3.1 contract suite
     * ({@code PgVectorHybridSearchContractTest} + {@code HybridParityIntegrationTest},
     * bead nexus-sbvg0).
     *
     * <p>Contract pinned by the P3.1 suite (RDR-155 §Query path Hybrid search; aligned with
     * the conexus xr7.8.7 fused reference that the xr7.8.9 go-live gate drives):
     * <ul>
     *   <li><strong>Text gate.</strong> A returned row must match at least one text signal:
     *       {@code chunk_tsv @@ plainto_tsquery('english', queryText)} OR trigram similarity
     *       between {@code queryText} and {@code chunk_text} above the implementation's
     *       threshold. A row with NO text signal never appears, however close its vector -
     *       semantic-only retrieval stays on {@link #search}. Zero text candidates returns
     *       an empty list (no silent vector fallback).
     *   <li><strong>Vector rank.</strong> Candidates are ordered by cosine distance
     *       ({@code embedding <=> query}) ascending, {@code chash} ascending on ties - the
     *       same ordering contract as {@link #search}.
     *   <li><strong>Trigram rescue.</strong> The {@code pg_trgm} leg exists for queries the
     *       english stemmer mishandles (typos, identifiers): a query that matches no FTS
     *       lexeme still returns rows whose text is trigram-similar.
     *       A gate text of more than {@link #LEXICAL_TRGM_MAX_WORDS} words skips this leg (nexus-seo4k, vectors-057).
     *   <li><strong>Same envelope as {@link #search}.</strong> Tenant RLS scope, per-dim
     *       dispatch with mixed-dim fail-loud, {@code collection IN (...)} multi-collection
     *       union, metadata {@code where} equality predicates ANDed with the text gate,
     *       {@code nResults} cap, flat row shape ({@code id}, {@code content},
     *       {@code distance}, {@code collection}, metadata flattened in).
     *   <li><strong>Selectivity-aware dispatch (nexus-lcogi; single-gate-eval nexus-x7z7l).</strong>
     *       ONE bounded fetch of the gate's chashes ({@code text_gate_probe_<dim>}, {@code
     *       LIMIT} {@link #SELECTIVE_GATE_MAX} {@code + 1}) both picks the plan and, for a
     *       SELECTIVE gate ({@code matches <=} {@link #SELECTIVE_GATE_MAX}), IS the gate
     *       evaluation: the fetched chashes are ranked by EXACT cosine distance via a {@code
     *       chash = ANY(...)} PK filter ({@code text_gated_search_by_chash_<dim>}, T2 [24219]
     *       finding B / vectors-011), so the expensive {@code <%} trigram heap-recheck runs
     *       ONCE, not twice (a standalone {@code COUNT(*)} probe followed by an independent
     *       re-evaluation of the same gate in the ranked query would recheck twice per call on
     *       a large code corpus; conexus-qsa). This preserves the lcogi fix: the rank never
     *       routes through the HNSW index, so a selective gate cannot be starved past {@code
     *       hnsw.max_scan_tuples} (lcogi: the retired HNSW-first plan returned 6/116k to 0).
     *       For a NON-SELECTIVE gate the bounded fetch hits the {@code LIMIT}, is discarded,
     *       and the HNSW-first plan is kept (a dense gate is found within the scan budget;
     *       materializing a huge gated set would spill {@code work_mem}). Superseded by
     *       RDR-156 P5.2 server-side RRF fusion (unified selectivity-aware); its P5.G gate
     *       verifies the selective case at production scale rather than re-fixing it.
     *   <li><strong>Trigram gate calibration anchor.</strong> The contract fixture
     *       pins the gate's discriminating range, not an exact threshold: the typo probe's
     *       candidate rows sit at word-similarity ≈ 0.9 (and plain trigram similarity
     *       ≈ 0.5 against these short fixture texts) and MUST pass; the no-signal rows sit
     *       at ≈ 0.1 and MUST NOT. <strong>P3.2 decision (recorded):</strong>
     *       {@code queryText <% chunk_text} (word_similarity) with
     *       {@code SET LOCAL pg_trgm.word_similarity_threshold = 0.6} - the operator form
     *       is gin_trgm_ops-indexable (vectors-002) where the function-call form is not;
     *       word_similarity (vs plain similarity) does not dilute with chunk length; the
     *       per-transaction pin removes cluster-config dependence. P3.G cross-checks this
     *       against the conexus xr7.8.9 production-scale calibration.
     * </ul>
     *
     * <p><strong>Seam B coverage note (P3.2):</strong> all current suites construct this
     * repository through the plain-Embedder constructor ({@code queryRouter} null); the
     * {@link EmbedderRouter#embedOneForCollection} branch of the hybrid query embed is
     * exercised by the P3.E harness (nexus-h3ked) which wires the production router
     * constructor - recorded there, not a silent gap.
     *
     * <p>No upper bound is applied to {@code nResults} by design: the result-size caps
     * the Chroma path enforces are Chroma-imposed quotas (RDR-155 §Retire - they fall
     * away with pgvector). Non-positive values fail loud.
     *
     * @param tenant          tenant principal for RLS scoping
     * @param queryText       search query - used for BOTH the text gate and the
     *                        server-side query embedding
     * @param collectionNames collection names to search (filtered union, single query)
     * @param nResults        maximum rows returned; must be >= 1
     * @param where           optional metadata equality predicates (ANDed); null/empty = none
     * @return text-gated rows sorted by cosine distance ascending; same flat row shape
     *         as {@link #search}
     * @throws IllegalArgumentException if {@code nResults < 1} (a non-positive LIMIT would
     *                                  silently unbound the query: LIMIT -1 means no limit)
     */
    /**
     * Delegates to the enriched path (includeSourceUri=false) so callers get chash+span,
     * symmetric with {@link #search(String, String, List, int, Map)} (fix #M3-cr).
     */
    public List<Map<String, Object>> hybridSearch(String tenant, String queryText,
                                                  List<String> collectionNames,
                                                  int nResults,
                                                  Map<String, Object> where) {
        return hybridSearchWithTokens(tenant, queryText, collectionNames, nResults, where, false).value();
    }

    /**
     * Token-aware sibling of {@link #hybridSearch} (bead nexus-ehc4q).
     * Returns hybrid search results alongside the embedding token count.
     *
     * @param includeSourceUri when true, resolves source_uri via catalog JOIN (opt-in, RDR-169 G5)
     */
    public Tokened<List<Map<String, Object>>> hybridSearchWithTokens(String tenant, String queryText,
                                                                      List<String> collectionNames,
                                                                      int nResults,
                                                                      Map<String, Object> where,
                                                                      boolean includeSourceUri) {
        return hybridSearchWithTokens(tenant, queryText, collectionNames, nResults, where, includeSourceUri,
                                      SELECTIVE_GATE_MAX);
    }

    /**
     * As above with the gate-selectivity cutoff explicit, so a test can send a fixture-scale gate down the dense
     * (HNSW-first) branch with a label filter, as {@link #hybridSearch(String, String, List, int, Map, int)} does
     * for a plain {@code where}. Production callers use the overload without the cutoff.
     */
    public Tokened<List<Map<String, Object>>> hybridSearchWithTokens(String tenant, String queryText,
                                                                      List<String> collectionNames,
                                                                      int nResults,
                                                                      Map<String, Object> where,
                                                                      boolean includeSourceUri,
                                                                      int selectiveGateMax) {
        return hybridSearchWithTokens(tenant, queryText, collectionNames, nResults, where, includeSourceUri,
                                      selectiveGateMax, null);
    }

    /**
     * {@link #hybridSearchWithTokens} restricted to an allow-list of chunk hashes (nexus-jypmj, RDR-232 {@code
     * chash_allow}); {@code null} is the unrestricted search, byte for byte. The restriction is on the candidate
     * set both sides of the fusion draw from: a row must be in the allow-list AND pass the text gate, and the
     * survivors are ranked by exact vector distance (see {@link #hybridRank}). An empty set returns no rows
     * without embedding the query.
     */
    public Tokened<List<Map<String, Object>>> hybridSearchWithTokens(String tenant, String queryText,
                                                                      List<String> collectionNames,
                                                                      int nResults,
                                                                      Map<String, Object> where,
                                                                      boolean includeSourceUri,
                                                                      byte[][] chashAllow) {
        return hybridSearchWithTokens(tenant, queryText, collectionNames, nResults, where, includeSourceUri,
                                      SELECTIVE_GATE_MAX, chashAllow);
    }

    /**
     * Both of the above explicit at once: the gate-selectivity cutoff (a test seam) and the {@code chash_allow}
     * restriction ({@code null} = none). An allow-list ignores the cutoff: its candidates are the allowed rows, so
     * there is no gate probe to size.
     */
    public Tokened<List<Map<String, Object>>> hybridSearchWithTokens(String tenant, String queryText,
                                                                      List<String> collectionNames,
                                                                      int nResults,
                                                                      Map<String, Object> where,
                                                                      boolean includeSourceUri,
                                                                      int selectiveGateMax,
                                                                      byte[][] chashAllow) {
        return hybridSearchWithTokens(tenant, queryText, collectionNames, nResults, where, includeSourceUri,
                                      selectiveGateMax, chashAllow, false);
    }

    /**
     * {@link #hybridSearchWithTokens} with {@code sensitivity=exclude} (nexus-rfvyy.7.3, RDR-243): the gate probe,
     * the selective by-chash rank and the HNSW-first rank all take the argument, so a chunk with a live sensitive
     * owner is dropped inside the statement and the page is filled from the rows that remain.
     */
    public Tokened<List<Map<String, Object>>> hybridSearchWithTokens(String tenant, String queryText,
                                                                      List<String> collectionNames,
                                                                      int nResults,
                                                                      Map<String, Object> where,
                                                                      boolean includeSourceUri,
                                                                      byte[][] chashAllow,
                                                                      boolean excludeSensitive) {
        return hybridSearchWithTokens(tenant, queryText, collectionNames, nResults, where, includeSourceUri,
                                      SELECTIVE_GATE_MAX, chashAllow, excludeSensitive);
    }

    /** Every knob explicit: the gate-selectivity cutoff, the {@code chash_allow} restriction and the exclusion. */
    public Tokened<List<Map<String, Object>>> hybridSearchWithTokens(String tenant, String queryText,
                                                                      List<String> collectionNames,
                                                                      int nResults,
                                                                      Map<String, Object> where,
                                                                      boolean includeSourceUri,
                                                                      int selectiveGateMax,
                                                                      byte[][] chashAllow,
                                                                      boolean excludeSensitive) {
        if (chashAllow != null && chashAllow.length == 0) {
            return new Tokened<>(List.of(), 0L);
        }
        // nexus-tko2w: the manifest-answered label keys leave the where the SQL receives; see ManifestLabelStage.
        var labelSplit = ManifestLabelStage.split(where);
        long[] tokensOut = {0L};
        List<String> skippedOut = new ArrayList<>();
        QueryVector[] ringOut = {null};
        List<Map<String, Object>> rows = hybridSearch(
            tenant, queryText, collectionNames,
            labelSplit.active() ? ManifestLabelStage.widen(nResults) : nResults,
            labelSplit.rest(), selectiveGateMax, tokensOut, skippedOut,
            labelSplit.active() ? ManifestPushdown.of(labelSplit.labels()) : null, chashAllow, ringOut,
            excludeSensitive);
        // RDR-169 G5: surface address triple additively (chash + span always; source_uri opt-in).
        // Enrichment runs BEFORE the label stage (nexus-tko2w): it resolves ONE owner's source_uri per
        // chash and writes it on every row of that chash, so a stage that had already expanded a shared
        // chunk into one row per document would have each of them overwritten with the same URI. The
        // stage re-points source_uri on the rows it expands, as searchWithTokens and
        // searchPerCollection do.
        enrichSearchRows(tenant, rows, includeSourceUri, labelSplit.active(), excludeSensitive);
        if (labelSplit.active()) {
            rows = labelStage().apply(tenant, rows, labelSplit.labels(), nResults);
        }
        return new Tokened<>(rows, tokensOut[0], skippedOut, ringOut[0]);
    }

    /**
     * Backward-compat 5-arg overload of {@link #hybridSearchWithTokens} (source_uri not included).
     */
    public Tokened<List<Map<String, Object>>> hybridSearchWithTokens(String tenant, String queryText,
                                                                      List<String> collectionNames,
                                                                      int nResults,
                                                                      Map<String, Object> where) {
        return hybridSearchWithTokens(tenant, queryText, collectionNames, nResults, where, false);
    }

    /**
     * Overload exposing the gate-selectivity threshold (nexus-lcogi). The 5-arg method
     * delegates here with {@link #SELECTIVE_GATE_MAX}; a caller (or test) that knows its
     * gate's selectivity can pin the dispatch — passing a small value forces the
     * non-selective (HNSW-first) branch on a fixture-scale corpus without seeding
     * {@code > SELECTIVE_GATE_MAX} matching rows.
     *
     * @param selectiveGateMax gate-match cutoff for the text-first vs HNSW-first dispatch;
     *                         must be {@code >= 1} (a non-positive value would route every
     *                         gate to HNSW-first and re-enable the collapse, so it is
     *                         rejected).
     */
    /** Package-private overload for tests pinning selectiveGateMax; discards token count
     *  and any skipped-collection names. */
    public List<Map<String, Object>> hybridSearch(String tenant, String queryText,
                                           List<String> collectionNames,
                                           int nResults,
                                           Map<String, Object> where,
                                           int selectiveGateMax) {
        return hybridSearch(tenant, queryText, collectionNames, nResults, where, selectiveGateMax, null, null, null, null,
                            null, false);
    }

    /**
     * RDR-191 Phase 4 (nexus-o8dil.16, F13 hazard): both the selective-gate and
     * dense-gate distance projections below name {@code embedding_<dim>} explicitly
     * via {@link DimTables#embeddingColumn(int)} rather than a bare {@code embedding}
     * column, for the same reason as {@link #searchWithTokens} — see that method's
     * javadoc for the F13 name-resolution hazard and the EXPLAIN-based proof that this
     * shape still binds to the dispatched dim's FULL HNSW index.
     *
     * <p><strong>DECISION (nexus-74zvm, F13 NULL-distance residual — GUARD chosen).</strong>
     * Same rationale as {@link #searchWithTokens}'s javadoc: both branches below now add
     * {@code embedding_<dim> IS NOT NULL} so a foreign-dim row (whose text CAN legitimately
     * match the FTS/trigram gate — the gate has no dim awareness) is excluded rather than
     * ranked with a NULL distance. For the dense-gate branch this is verified not to defeat
     * the FULL HNSW bind, same as {@link #searchWithTokens} ({@code
     * PgVectorRepositoryRawSqlPlanShapeTest}'s guarded-shape EXPLAIN proof); the
     * selective-gate branch ranks with index scans off (hybridRank, nexus-f3yqd.8), so it
     * never binds HNSW and its guard is pure correctness. That exactness comes from the
     * setting, not the SQL: HybridSelectiveRankIndexScanTest shows the rank plans through
     * the leaf HNSW without it.
     */
    private List<Map<String, Object>> hybridSearch(String tenant, String queryText,
                                           List<String> collectionNames,
                                           int nResults,
                                           Map<String, Object> where,
                                           int selectiveGateMax,
                                           long[] tokensOut,
                                           List<String> skippedOut,
                                           ManifestPushdown.Plan manifest,
                                           byte[][] chashAllow,
                                           QueryVector[] ringOut,
                                           boolean excludeSensitive) {
        if (collectionNames == null || collectionNames.isEmpty()) {
            return List.of();
        }
        // queryText is bound as a raw text parameter (plainto_tsquery + trgm <%); a
        // NUL-bearing query would hit the same UTF8-0x00 rejection the upsert path
        // sanitizes (nexus-rvfwj sibling hole, dual-review H1).
        queryText = stripNul(queryText);
        if (nResults < 1) {
            // LIMIT -1 is "no limit" in Postgres - a non-positive value would silently
            // unbound the query instead of capping it.
            throw new IllegalArgumentException("nResults must be >= 1, got " + nResults);
        }
        if (selectiveGateMax < 1) {
            // A non-positive threshold routes EVERY gate to the HNSW-first branch
            // (matchCount >= 0 is always > a non-positive cutoff), silently re-enabling
            // the lcogi selective-gate collapse. Reject rather than mis-dispatch.
            throw new IllegalArgumentException(
                "selectiveGateMax must be >= 1, got " + selectiveGateMax);
        }
        // RDR-204 Phase 2 fix round (nexus-ft04v.16 fix round, C1): drop any
        // unregistered name before the dim check rather than aborting the whole
        // fan-out — see registeredSurvivors' own javadoc.
        collectionNames = registeredSurvivors(tenant, collectionNames, "hybridSearch", skippedOut);
        int dim = dimForCollection(tenant, collectionNames.get(0));
        for (String col : collectionNames) {
            int colDim = dimForCollection(tenant, col);
            if (colDim != dim) {
                throw new IllegalArgumentException(
                    "mixed dimensions in one hybrid-search call: '" + collectionNames.get(0)
                    + "' is " + dim + "-dim but '" + col + "' is " + colDim
                    + "-dim - one query vector cannot serve both spaces");
            }
        }
        // RDR-225: the probe and both rank functions read ONE model's partition.
        final String model = requireHomogeneousModel(tenant, collectionNames);

        EmbedResult hybridEmbed = embedQuery(tenant, collectionNames.get(0), queryText, dim);
        if (tokensOut != null) tokensOut[0] = hybridEmbed.tokens();
        Vector queryVec = Vector.of(hybridEmbed.embeddings().get(0));
        WherePlan wherePlan = planWhere(where).withManifest(manifest).withExcludeSensitive(excludeSensitive);
        // RDR-229 P3.5c: gate 3 read once; from it the text-gated twins run over all the resolved ids.
        final CollectionSelector sel = IdOnly.selector(tenantScope, tenant, collectionNames);
        String gateQueryText = queryText;

        Result<? extends Record> result = SearchStatementTimeoutException.<Result<? extends Record>>mapping(
            tenant, nResults, searchBoundMs(), collectionNames, () -> "hybrid",
            () -> tenantScope.withTenant(tenant, ctx ->
                hybridRank(ctx, dim, queryVec, gateQueryText, sel, wherePlan, nResults, selectiveGateMax,
                           model, tenant, PgVectorRepository::searchBoundMs, false, chashAllow, null)));
        if (ringOut != null) {
            // nexus-4lnn1.1.7: the recall canary's query ring, by the rule /search follows. The rows are the text-gated
            // ones, so on a fan-out the nearest gated row names the arm.
            ringOut[0] = new java.util.LinkedHashSet<>(collectionNames).size() == 1
                ? QueryVector.alone(model, hybridEmbed.embeddings().get(0), collectionNames.get(0))
                : new QueryVector(model, hybridEmbed.embeddings().get(0), nearestCollection(result));
        }

        List<Map<String, Object>> rows = new ArrayList<>(result.size());
        for (Record rec : result) {
            // RDR-169 Phase B fix round 1 (Gap 2): retention rides along for response-shape consistency
            // with plain search; the text gate keeps a reference-only row from reaching here in practice.
            rows.add(searchRow(rec));
        }
        return rows;
    }

    /**
     * The text-gated statements of {@link #hybridSearch}, in a transaction the caller opened: the
     * statement bound, the gate probe, then the selective by-chash rank or the HNSW-first rank. Shared by
     * {@link #hybridSearch} and the lexical arm of {@link #searchPerCollection} (nexus-xd2rc).
     *
     * @param statementTimeoutMs the statement bound, evaluated when it is set
     * @param rebind when true the bound is evaluated and set again before the rank and before an exact
     *        re-run, so a fan-out arm's later statements are bounded by the budget that remains, as
     *        {@link #runArm}'s are; false keeps the first bound for every statement
     */
    private Result<? extends Record> hybridRank(DSLContext ctx, int dim, Vector queryVec, String rawGateText,
                                                CollectionSelector sel, WherePlan wherePlan, int nResults,
                                                int selectiveGateMax, String model, String tenant,
                                                java.util.function.IntSupplier statementTimeoutMs,
                                                boolean rebind, byte[][] chashAllow,
                                                SharedLexicalProbe.ArmPlan shared) {
        // nexus-bbtc2: a one-token gate text is matched by substring, so the token itself is the pattern; surrounding
        // whitespace would only make the pattern miss.
        final String trgmMode = lexicalTrgmMode(rawGateText);
        final String gateQueryText = LexicalGateProbe.gateQueryText(rawGateText, trgmMode);
        // nexus-g17tf: bound EVERY statement in this transaction -- the gate probe (a
        // <% trigram heap-recheck), the selective rank, and the HNSW-first rank all
        // inherit it. Set here, before the first fetch, rather than per branch: a
        // branch without HNSW is still a scan that can pin xmin. First of the GUC round
        // trips so the rest run under its network bound too (nexus-u9zkn).
        PgSession.setSearchStatementTimeout(ctx, statementTimeoutMs.getAsInt());
        // nexus-zrcj7 (coordinator finding, T2 [24216]): restores the lcogi/x7z7l
        // selectivity-aware two-branch dispatch (bounded gate probe -> chash-ranked
        // selective path vs HNSW-first fallback) as three generated schema functions,
        // byte-equivalent to the retired Java dispatch (see vectors-011's own header
        // for the derivation from git history). Probe cap and comparison are
        // unchanged: LIMIT selectiveGateMax + 1, dispatch on matches <= selectiveGateMax.
        final int probeCap = LexicalGateProbe.probeCap(selectiveGateMax);
        LexicalGateProbe.setGateGucs(ctx, trgmMode);
        // nexus-6nkn3: a custom plan per execution so the planner sees the
        // collection set's selectivity (a cached generic HNSW plan on a tiny
        // collection ran ~30s and returned EMPTY in production).
        PgSession.setSearchPlanCacheMode(ctx);

        if (chashAllow != null) {
            // nexus-jypmj (RDR-232 chash_allow): the candidates are the allowed rows, so there is no gate probe to
            // size and no HNSW-first branch to choose. Rank the allowed rows that pass the text gate, exactly:
            // index scans off, so the planner reads the allowed rows by the primary key and sorts them by distance
            // and the HNSW index is never a candidate plan.
            PgSession.disableIndexScanForExactFallback(ctx);
            if (wherePlan.manifest() != null) {
                // nexus-p89h4 with nexus-jypmj: manifest_search_<dim> with BOTH p_query_text and p_chashes set applies
                // the text gate and `chash = ANY(p_chashes)` as independent conjuncts, which is
                // text_gated_search_allowed_<dim>, plus the manifest EXISTS inside the scan.
                return ctx.selectFrom(
                    manifestSearchFn(dim, queryVec, gateQueryText, chashAllow, sel, wherePlan, nResults, model,
                                     tenant)).fetch();
            }
            return ctx.selectFrom(textGatedAllowedFn(dim, queryVec, gateQueryText, chashAllow, sel, wherePlan, nResults,
                                                     model, tenant)).fetch();
        }

        // T2 [24219] critique finding B (single-gate-eval restored, nexus-x7z7l/
        // conexus-qsa): the probe is now SETOF bytea, not a scalar COUNT -- ONE
        // bounded fetch both decides the plan (row count vs selectiveGateMax) AND,
        // for the selective case, supplies the exact chash set the rank query below
        // reuses via a cheap chash = ANY(...) PK filter, never re-running the
        // expensive `<%` trigram gate a second time.
        // nexus-bbtc2: a fan-out lexical arm whose collection the request's shared probe already answered for
        // (SharedLexicalProbe) skips its own probe: the shared answer is the chash set this probe would have
        // returned for colls, or that the collection is dense. Either way the rank below is the one this probe's
        // result would have chosen, so the arm's rows are the same. No probe ran, so the bound set above is current.
        final byte[][] chashes;
        if (shared instanceof SharedLexicalProbe.RankChashes ranked) {
            chashes = ranked.chashes();
        } else if (shared instanceof SharedLexicalProbe.RankDense) {
            chashes = null;
        } else {
            org.jooq.Table<?> probeFn = LexicalGateProbe.textGateProbeFn(dim, gateQueryText, sel, wherePlan, probeCap, model, tenant);
            Result<? extends Record> probeResult = ctx.selectFrom(probeFn).fetch();
            int matches = probeResult.size();
            if (rebind) {
                PgSession.setSearchStatementTimeout(ctx, statementTimeoutMs.getAsInt());
            }
            if (matches <= selectiveGateMax) {
                byte[][] probed = new byte[matches][];
                for (int i = 0; i < matches; i++) {
                    probed[i] = probeResult.get(i).get(0, byte[].class);
                }
                chashes = probed;
            } else {
                chashes = null;
            }
        }

        if (chashes != null) {
            // Selective: rank ONLY the probe's own chash set + scope, no text-gate
            // re-evaluation -- text_gated_search_by_chash_<dim> (vectors-011).
            // matches == 0 needs no special empty-gate case: chash = ANY('{}') is
            // false for every row, so the rank query naturally returns zero rows.
            // nexus-p89h4, nexus-f3yqd.8: the candidate set is already materialised (at most selectiveGateMax
            // chashes), so the rank is made exact outright, with or without a manifest predicate. Left to the
            // planner, a table whose statistics say the chash set is a large share of the leaf takes the leaf's
            // HNSW index for ORDER BY ... LIMIT n; without hnsw.iterative_scan (this branch sets none) that scan
            // yields ef_search candidates nearest the query, the chash = ANY(...) filter (and the manifest
            // EXISTS, when there is one) rejects every one when the gated rows lie far from the query, and the
            // statement returns EMPTY (HybridSelectiveRankIndexScanTest: 0 of 10 rows on 2000 gated of 4000).
            // Whether it does depends on the table statistics (an analysed table does, a fresh one does not),
            // which is how a green class went red once the full suite ran it after others. Bitmap scans stay
            // on, so the chash = ANY(...) key lookup and the EXISTS probes still use the primary keys. The
            // setting is transaction-local and this branch returns after the rank, so nothing later inherits it.
            PgSession.disableIndexScanForExactFallback(ctx);
            if (wherePlan.manifest() != null) {
                // nexus-p89h4: with a manifest predicate the same exact rank also tests the EXISTS, so the cut
                // that follows never sees a chunk no owner of which passes.
                return ctx.selectFrom(
                    manifestSearchFn(dim, queryVec, null, chashes, sel, wherePlan, nResults, model, tenant)).fetch();
            }
            return ctx.selectFrom(textGatedByChashFn(dim, queryVec, chashes, sel, wherePlan, nResults, model, tenant)).fetch();
        }
        // HNSW-first for a dense gate: keep HNSW scanning past ef_search
        // (text_gated_search_hnsw_first_<dim>, vectors-011, inlines so these GUCs
        // govern its own body exactly as they governed the retired raw SQL).
        PgSession.setLocal(ctx, "hnsw.iterative_scan", "relaxed_order");
        // nexus-4ktfm: crowd-out headroom for the traversal itself (see
        // PgSession.DEFAULT_EF_SEARCH_FLOOR).
        PgSession.setHnswEfSearch(ctx, nResults);
        // nexus-wbfpw.47: raise the iterative-scan budget so recall holds past 95% dead.
        PgSession.setHnswScanBudget(ctx);
        if (wherePlan.manifest() != null) {
            return exactSelectFrom(ctx, nResults,
                manifestSearchFn(dim, queryVec, gateQueryText, null, sel, wherePlan, nResults, model, tenant),
                rebind ? statementTimeoutMs : null, true, tenant, String.join(",", sel.names()),
                manifestQualifying(ctx, sel, wherePlan, model, tenant, true,
                                   gateQueryText));
        }
        org.jooq.Table<?> hnswFirstFn = textGatedHnswFirstFn(dim, queryVec, gateQueryText, sel, wherePlan, nResults, model,
                                                             tenant);
        // nexus-bq06h: exactOnUnderReturn wraps ONLY the HNSW-first branch, exactly
        // as it wrapped the retired raw-SQL HNSW-first branch -- the selective branch
        // ranks the complete materialized gate with index scans off (nexus-f3yqd.8,
        // above), so it is exact and needs no fallback.
        return exactSelectFrom(ctx, nResults, hnswFirstFn, rebind ? statementTimeoutMs : null);
    }

    /**
     * Fetch specific chunk IDs from a collection.
     *
     * @param includeSourceUri when true, resolves source_uris via catalog JOIN (opt-in, RDR-169 G5)
     * @return Chroma-style envelope {@code {ids: List<String>, documents: List<String>,
     *         metadatas: List<Map>}} plus {@code chashes}/{@code spans} always and
     *         {@code source_uris} when requested; IDs not present (or not visible
     *         under RLS) are omitted; {@code limit}/{@code offset} paginate in chash
     *         order (same ordering as {@link #list})
     */
    public Map<String, Object> get(String tenant, String collection,
                                   List<String> ids, int limit, int offset,
                                   boolean includeSourceUri) {
        return get(tenant, collection, ids, limit, offset, includeSourceUri, false);
    }

    /**
     * {@link #get(String, String, List, int, int, boolean)} with RDR-243's {@code sensitivity} (nexus-rfvyy.7.4).
     * When {@code excludeSensitive} is true a chunk with any live sensitive owner is dropped INSIDE the statement's
     * WHERE ({@link ChunkSensitivity#notSensitive}), so {@code limit}, {@code offset} and the {@code count} window
     * are all taken over the surviving rows, never trimmed after the fetch. The envelope always carries {@code
     * sensitives}, a list of booleans parallel to {@code ids}, from one {@code chunk_sensitive_many} call over the
     * returned chashes after the read; under the exclusion every entry is false.
     */
    public Map<String, Object> get(String tenant, String collection,
                                   List<String> ids, int limit, int offset,
                                   boolean includeSourceUri, boolean excludeSensitive) {
        return get(tenant, collection, ids, limit, offset, includeSourceUri, excludeSensitive,
                   StoreGetProjection.FULL);
    }

    /**
     * {@link #get(String, String, List, int, int, boolean, boolean)} projected to what the caller reads
     * (nexus-f3yqd, {@link StoreGetProjection}): the statement selects only the projected columns, and the
     * envelope omits the key of one it did not select. {@code count}, {@code sensitives}, {@code chashes} and
     * {@code spans} are always present; {@code spans} are derived from the span keys the statement still reads.
     */
    public Map<String, Object> get(String tenant, String collection,
                                   List<String> ids, int limit, int offset,
                                   boolean includeSourceUri, boolean excludeSensitive,
                                   StoreGetProjection projection) {
        int dim = dimForCollection(tenant, collection);
        if (ids == null || ids.isEmpty()) {
            // Predates the projection (nexus-f3yqd) and ignores it: no row is read, so there is nothing to omit. It
            // returns the old shape (documents and metadatas keys, no count, chashes or spans); a caller that
            // sends include with no ids sees that, not the projected envelope.
            return Map.of("ids", List.of(), "documents", List.of(), "metadatas", List.of(), "sensitives", List.of());
        }

        DimTables.ChunkTable ch = DimTables.CHUNKS.get(dim);
        // nexus-hdx2u E3 (fix-round, round-1 critique Significant-1): matched-
        // LIVE row count is a COUNT(*) OVER() WINDOW FUNCTION in the SAME
        // SELECT statement as the page fetch — ONE statement, ONE snapshot.
        // The original shape (two sequential statements: page SELECT then a
        // separate ctx.fetchCount) each took a FRESH snapshot under READ
        // COMMITTED (the documented understanding at
        // CatalogRepository.java:4471-4478), so a concurrent committed write
        // between them could make count > returned with NO real truncation —
        // exactly the false positive the client's E4 raise must not see.
        // Standard SQL processing order (FROM/WHERE -> window functions ->
        // ORDER BY -> LIMIT/OFFSET) means the window function counts the
        // FULL WHERE-matched set BEFORE LIMIT/OFFSET trims it to the page,
        // and every row in the trimmed page carries the identical value —
        // so any row's count is the answer, or 0 when the page is empty.
        var countField = DSL.count().over();
        long[] emptyPageCountHolder = {-1L};
        final org.jooq.Condition scope = chunkScope(ch, tenant, collection);
        var result = tenantScope.withTenant(tenant, ctx -> {
            org.jooq.Condition cond = scope.and(ch.chash().in(ids))
                                          .and(liveChunksCondition(ctx, ch))
                                          .and(excludeSensitive ? notSensitiveCondition(ch) : DSL.trueCondition());
            var rows = ctx.select(projection.selectFields(ch, countField))
               .from(ch.table())
               // nexus-8j1zx: exclude tombstoned docs' chunks (RDR-156 Decision 6);
               // this fetch-by-id read was structurally invisible to the nexus-3ck2g
               // searchWithTokens/hybridSearch fix and its gate.
               .where(cond)
               .orderBy(ch.chash().asc())
               .limit(limit).offset(offset)
               .fetch();
            // nexus-hdx2u E3 (fix-round 2, T1 338f7b9a — round-2 code review):
            // COUNT(*) OVER() rides on the RETURNED rows, so an empty page
            // (offset beyond the matched set, or limit=0) has no row to carry
            // the window value and matchedLive silently defaulted to 0 —
            // wrong whenever the matched-live set is non-empty (probe:
            // 5 live chunks, offset=100 -> count 0). Fall back to a real
            // fetchCount with the IDENTICAL `cond` for the empty-page case
            // only. The snapshot-race concern that motivated the window
            // function (T1 fa2f73e6 / T2 [21384]) is MOOT here: there are
            // no returned rows for a second-statement count to be
            // inconsistent WITH — nothing to race against.
            if (rows.isEmpty()) {
                emptyPageCountHolder[0] = ctx.fetchCount(ch.table(), cond);
            }
            return rows;
        });

        List<String> outIds = new ArrayList<>(result.size());
        List<String> outDocs = new ArrayList<>(result.size());
        List<Map<String, Object>> outMetas = new ArrayList<>(result.size());
        long matchedLive = emptyPageCountHolder[0] >= 0 ? emptyPageCountHolder[0] : 0L;
        for (var rec : result) {
            outIds.add(rec.get(0, String.class));
            outDocs.add(rec.get(1, String.class));
            JSONB meta = rec.get(2, JSONB.class);
            outMetas.add(fromJson(meta != null ? meta.data() : null));
            matchedLive = rec.get(countField).longValue();
        }
        Map<String, Object> envelope = new LinkedHashMap<>(
            Map.of("ids", outIds, "documents", outDocs, "metadatas", outMetas));
        if (!projection.documents()) envelope.remove("documents");
        // nexus-hdx2u E3: additive matched-LIVE-rows-before-LIMIT count, so the
        // client can detect a truncated page (count > len(returned)) instead of
        // silently treating a beyond-the-page id as absent. Single-statement/
        // single-snapshot (see above) — never a race between two reads.
        envelope.put("count", matchedLive);
        // RDR-169 G5: surface address triple additively as parallel lists (source_uri opt-in)
        var enriched = enrichGetEnvelope(tenant, collection, envelope, includeSourceUri);
        // Spans are derived from the metadata above; a caller that excluded metadatas gets the spans, not the keys.
        if (!projection.metadatas()) { enriched = new LinkedHashMap<>(enriched); enriched.remove("metadatas"); }
        return withSensitives(tenant, collection, enriched, excludeSensitive);
    }

    /** The exclusion predicate over a chunk-table row: no live owner of the chunk is sensitive. */
    private org.jooq.Condition notSensitiveCondition(DimTables.ChunkTable ch) {
        return ChunkSensitivity.notSensitive(ch.tenantId(), ch.collectionId(),
                                             ch.table().field("chash", byte[].class));
    }

    /**
     * Add {@code sensitives} to a get envelope: booleans parallel to {@code ids}, true when any LIVE owner of the
     * chunk is sensitive, from ONE {@code chunk_sensitive_many} call over the returned chashes (nexus-rfvyy.7.4,
     * RDR-243 Technical Design item 3). The existing keys are untouched.
     */
    @SuppressWarnings("unchecked")
    private Map<String, Object> withSensitives(String tenant, String collection, Map<String, Object> envelope,
                                               boolean excludeSensitive) {
        List<String> ids = (List<String>) envelope.get("ids");
        if (!ids.isEmpty()) runBeforeSensitiveLookupHook();
        Set<String> sensitiveIds = ids.isEmpty() ? Set.of()
            : tenantScope.withTenant(tenant, ctx -> ChunkSensitivity.sensitiveChashes(ctx, tenant, collection, ids));
        List<Boolean> flags = new ArrayList<>(ids.size());
        for (String id : ids) flags.add(sensitiveIds.contains(id));
        Map<String, Object> out = new LinkedHashMap<>(envelope);
        out.put("sensitives", flags);
        if (excludeSensitive && flags.contains(Boolean.TRUE)) {
            // A document flagged since the read: drop its rows from every list parallel to ids, and from the count.
            // Under exclude no returned row is sensitive, so "sensitives" comes back all false.
            int dropped = 0;
            for (Boolean f : flags) if (f) dropped++;
            for (var e : out.entrySet()) {
                if (e.getValue() instanceof List<?> l && l.size() == ids.size()) {
                    List<Object> kept = new ArrayList<>(ids.size() - dropped);
                    for (int i = 0; i < l.size(); i++) if (!flags.get(i)) kept.add(l.get(i));
                    e.setValue(kept);
                }
            }
            if (out.get("count") instanceof Number n) out.put("count", Math.max(0L, n.longValue() - dropped));
        }
        return out;
    }

    /**
     * The rows among {@code ids} physically stored in {@code collection}, in chash
     * order, ignoring liveness: {@code {ids, metadatas}}, never content. RDR-192
     * Step 5 amendment (nexus-wbfpw.10, Sam 2026-09-27: split inventory from
     * liveness): every read that returns content uses live(c) ({@link
     * #liveChunksCondition}), but a caller whose question is "is this chunk stored
     * here, and what does its metadata say" (existing_ids: catalog verify, the
     * migration ETL, skip-existing; the manifest
     * backfill's reverse lookup) must see a stored chunk whether or not it has a
     * live owner. The where-scan reads offer the same with {@code includeNonLive}.
     */
    public Map<String, Object> presentRows(String tenant, String collection, List<String> ids) {
        return presentRows(tenant, collection, ids, false);
    }

    /**
     * {@link #presentRows(String, String, List)} under RDR-243's {@code sensitivity} (nexus-rfvyy.7.4): with {@code
     * excludeSensitive} a chunk with a live sensitive owner is not listed, as on the content reads.
     */
    public Map<String, Object> presentRows(String tenant, String collection, List<String> ids,
                                           boolean excludeSensitive) {
        if (ids == null || ids.isEmpty()) {
            return Map.of("ids", List.of(), "metadatas", List.of());
        }
        int dim = dimForCollection(tenant, collection);
        DimTables.ChunkTable ch = DimTables.CHUNKS.get(dim);
        final org.jooq.Condition scope = chunkScope(ch, tenant, collection);
        var rows = tenantScope.withTenant(tenant, ctx ->
            ctx.select(ch.chash(), ch.metadata())
               .from(ch.table())
               .where(scope.and(ch.chash().in(ids))
                   .and(excludeSensitive ? notSensitiveCondition(ch) : DSL.trueCondition()))
               .orderBy(ch.chash().asc())
               .fetch());
        List<String> outIds = new ArrayList<>(rows.size());
        List<Map<String, Object>> outMetas = new ArrayList<>(rows.size());
        for (var rec : rows) {
            outIds.add(rec.value1());
            JSONB meta = rec.value2();
            outMetas.add(fromJson(meta != null ? meta.data() : null));
        }
        return Map.of("ids", outIds, "metadatas", outMetas);
    }

    /** Backward-compat 5-arg overload of {@link #get} (source_uri not included). */
    public Map<String, Object> get(String tenant, String collection,
                                   List<String> ids, int limit, int offset) {
        return get(tenant, collection, ids, limit, offset, false);
    }

    /**
     * Stored embeddings for {@code ids} (bead nexus-pebfx.7).
     *
     * <p>The Python search engine fetches result vectors post-search for the
     * contradiction check and Ward-clustering grouping
     * ({@code search_engine._fetch_embeddings_for_results}); without this the
     * client raised {@code NotImplementedError} and both features silently
     * degraded on every service-mode search.
     *
     * @return envelope {@code {ids: List<String>, embeddings: List<List<Float>>}}
     *         in REQUEST order; ids not present (or invisible under RLS) are
     *         OMITTED — Chroma {@code get(include=["embeddings"])} parity; the
     *         Python caller treats {@code N < len(ids)} as a per-collection
     *         fetch failure.
     */
    public Map<String, Object> getEmbeddings(String tenant, String collection,
                                             List<String> ids) {
        int dim = dimForCollection(tenant, collection);
        if (ids == null || ids.isEmpty()) {
            return Map.of("ids", List.of(), "embeddings", List.of());
        }
        // The collection's model (registry row, cached in-process; dimForCollection just resolved it).
        final String model = CollectionRegistry.lookup(tenantScope, tenant, collection).embeddingModel();
        var result = tenantScope.withTenant(tenant, ctx ->
            getEmbeddingsQuery(ctx, dim, tenant, model, collection, ids, gate3).fetch());

        Map<String, List<Float>> byChash = new HashMap<>();
        for (var rec : result) {
            Vector v = rec.value2();
            List<Float> floats = new ArrayList<>();
            if (v != null) for (float f : v.floats()) floats.add(f);
            byChash.put(rec.value1(), floats);
        }
        List<String> outIds = new ArrayList<>();
        List<List<Float>> outEmbeddings = new ArrayList<>();
        for (String id : ids) {
            List<Float> vec = byChash.get(id);
            if (vec != null) {
                outIds.add(id);
                outEmbeddings.add(vec);
            }
        }
        return Map.of("ids", outIds, "embeddings", outEmbeddings);
    }

    /**
     * The statement {@link #getEmbeddings} runs, apart from running it, so
     * {@code GetEmbeddingsPruningIntegrationTest} reads the plan of the engine's own statement and not of a copy.
     *
     * <p>RDR-225: {@code nexus.chunks} is LIST-partitioned by {@code embedding_model}, then by
     * {@code tenant_id}. The row-level-security policy is {@code current_setting}-based, so it cannot prune
     * leaves at plan time; without the explicit {@code embedding_model} and {@code tenant_id} predicates the
     * planner appends every (model, tenant) leaf and runs the live-owner function against each (measured on the
     * managed cloud: about 1.2 s per call, 14 to 22 calls per search). With them it plans to the one leaf, as
     * {@link #probeSelectedRowsQuery} does. {@code model} is the collection's registry row
     * ({@link CollectionRegistry#lookup}, cached in-process); {@code tenant} is the tenant the statement runs as.
     *
     * <p>{@code TombstoneFilterGateTest} requires every named get-family method to call
     * {@link #liveChunksCondition} by name; this builder is that call site for {@code getEmbeddings}.
     */
    static org.jooq.Select<? extends org.jooq.Record2<String, Vector>> getEmbeddingsQuery(
            DSLContext ctx, int dim, String tenant, String model, String collection, List<String> ids) {
        return getEmbeddingsQuery(ctx, dim, tenant, model, collection, ids, Gate3.never());
    }

    /** {@link #getEmbeddingsQuery(DSLContext, int, String, String, String, List)} that selects by collection id once {@code gate3} holds (RDR-229 P3.5c). */
    static org.jooq.Select<? extends org.jooq.Record2<String, Vector>> getEmbeddingsQuery(
            DSLContext ctx, int dim, String tenant, String model, String collection, List<String> ids, Gate3 gate3) {
        DimTables.ChunkTable ch = DimTables.CHUNKS.get(dim);
        return ctx.select(ch.chash(), ch.embedding())
               .from(ch.table())
               // nexus-8j1zx: exclude tombstoned docs' chunks (RDR-156 Decision 6).
               // nexus-oizh7 D1 hazard (see dimForCollection's DECISION for the general
               // dim-scoping contract this guard instantiates — embedding-column reads
               // ARE dim-guarded): without ch.embedding().isNotNull(), a foreign-dim row
               // matches this predicate, the un-dispatched embedding column is null, and
               // the hydration loop stores an EMPTY list for that chash rather than
               // omitting it -- violating getEmbeddings' own Chroma-parity "ids not
               // present are OMITTED" contract.
               .where(chunkScope(ch, tenant, model, collection, gate3))
               .and(ch.chash().in(ids))
               .and(ch.embedding().isNotNull())
               .and(liveChunksCondition(ctx, ch));
    }

    /**
     * Get chunks matching a metadata {@code where} equality filter, paginated in
     * chash order (RDR-155 P4a.2, bead nexus-1k8s1).
     *
     * <p>The incremental-sync staleness check's shape: the Python
     * {@code _ServiceCollectionStub.get(where=...)} asks for chunks whose
     * {@code source_key} / {@code content_hash} match. Plain-equality predicates
     * (ANDed) and the common single-field Chroma operator-form
     * ({@code $eq}/{@code $ne}/{@code $in}/{@code $nin}, plus the
     * {@code $gte}/{@code $lte}/{@code $gt}/{@code $lt} range operators since
     * nexus-4l80g) are supported via {@link #metadataCondition} — kept to the
     * same operator subset {@link #search} applies via {@link #planWhere}
     * (nexus-05bfd, nexus-zrcj7). Unsupported operator shapes fail
     * loud with 400 rather than silently matching nothing; compound
     * {@code $and}/{@code $or} remains untranslated.
     *
     * <p>A key {@link ManifestLabelStage} answers is not compared on the chunk row but per owning document from the
     * catalog (nexus-u9dc5, {@link #getWhereCondition}).
     *
     * @param where metadata equality predicates (ANDed); null/empty returns the
     *              collection paginated (the {@code store-get}-without-ids shape)
     * @return Chroma-style envelope {@code {ids, documents, metadatas}} aligned by
     *         index, chash ascending
     */
    public Map<String, Object> getWhere(String tenant, String collection,
                                        Map<String, Object> where,
                                        int limit, int offset,
                                        boolean includeSourceUri) {
        return getWhere(tenant, collection, where, limit, offset, includeSourceUri, false);
    }

    /**
     * {@link #getWhere(String, String, Map, int, int, boolean)} with the RDR-192
     * Step 5 amendment (nexus-wbfpw.10, Sam 2026-09-27: split inventory from
     * liveness) physical-scan mode. {@code includeNonLive=true} answers "what is
     * physically stored matching {@code where}", ignoring {@link
     * #liveChunksCondition} entirely — the maintenance shape ({@code nx catalog
     * reconcile} / {@code nx index}'s manifest self-heal, the legacy
     * doc_id-keyed misclassified-chunk prune) that must see a chunk with no live
     * own-collection manifest owner, exactly the population it exists to find.
     *
     * <p>Envelope under {@code includeNonLive=true} is {@code {ids, metadatas}}
     * ONLY — never {@code documents} or embeddings, so a physical scan cannot be
     * used to read content live(c) would otherwise hide. Enforced at the HTTP
     * boundary ({@code VectorHandler}), not here: this method simply never
     * selects {@code chunk_text} on that branch.
     */
    public Map<String, Object> getWhere(String tenant, String collection,
                                        Map<String, Object> where,
                                        int limit, int offset,
                                        boolean includeSourceUri,
                                        boolean includeNonLive) {
        return getWhere(tenant, collection, where, limit, offset, includeSourceUri, includeNonLive, false);
    }

    /**
     * {@link #getWhere(String, String, Map, int, int, boolean, boolean)} with RDR-243's {@code sensitivity}
     * (nexus-rfvyy.7.4): under {@code excludeSensitive} the live read drops a chunk with any live sensitive owner
     * inside its WHERE ({@link ChunkSensitivity#notSensitive}), so paging is taken over the surviving rows, and the
     * envelope carries {@code sensitives} parallel to {@code ids}. The physical-scan mode ({@code includeNonLive})
     * returns ids and metadata, never text, and so is not flagged; under {@code excludeSensitive} it too drops a
     * chunk with a live sensitive owner, so "exclude" means one thing on every branch of the route (a chunk with no
     * live owner is never sensitive, so the maintenance inventory that reads the unowned chunks is unaffected).
     */
    public Map<String, Object> getWhere(String tenant, String collection,
                                        Map<String, Object> where,
                                        int limit, int offset,
                                        boolean includeSourceUri,
                                        boolean includeNonLive,
                                        boolean excludeSensitive) {
        int dim = dimForCollection(tenant, collection);
        DimTables.ChunkTable ch = DimTables.CHUNKS.get(dim);
        org.jooq.Condition finalCond = chunkScope(ch, tenant, collection)
            .and(getWhereCondition(ch, where, gate3, collection));

        if (includeNonLive) {
            var nonLiveResult = tenantScope.withTenant(tenant, ctx -> {
                // nexus-u9dc5: a custom plan per execution, so the bound path of the where stays a constant of the
                // plan (see getWhereCondition) and pgjdbc's switch to a generic plan after five executions cannot
                // put the per-chunk guards back.
                PgSession.setSearchPlanCacheMode(ctx);
                return ctx.select(ch.chash(), ch.metadata())
                   .from(ch.table())
                   .where(finalCond.and(excludeSensitive ? notSensitiveCondition(ch) : DSL.trueCondition()))
                   .orderBy(ch.chash().asc())
                   .limit(limit).offset(offset)
                   .fetch();
            });
            List<String> nonLiveIds = new ArrayList<>(nonLiveResult.size());
            List<Map<String, Object>> nonLiveMetas = new ArrayList<>(nonLiveResult.size());
            for (var rec : nonLiveResult) {
                nonLiveIds.add(rec.value1());
                JSONB meta = rec.value2();
                nonLiveMetas.add(fromJson(meta != null ? meta.data() : null));
            }
            return new LinkedHashMap<>(Map.of("ids", nonLiveIds, "metadatas", nonLiveMetas));
        }

        org.jooq.Condition driver = manifestDriverCondition(ch, tenant, collection, where, gate3);
        var result = tenantScope.withTenant(tenant, ctx -> {
            // nexus-u9dc5: a custom plan per execution, as in the physical-scan branch above.
            PgSession.setSearchPlanCacheMode(ctx);
            return ctx.select(ch.chash(), ch.chunkText(), ch.metadata())
               .from(ch.table())
               // nexus-8j1zx: exclude tombstoned docs' chunks (RDR-156 Decision 6);
               // this fetch-by-where read was structurally invisible to the
               // nexus-3ck2g searchWithTokens/hybridSearch fix and its gate.
               .where(finalCond.and(liveChunksCondition(ctx, ch)).and(driver)
                   .and(excludeSensitive ? notSensitiveCondition(ch) : DSL.trueCondition()))
               .orderBy(ch.chash().asc())
               .limit(limit).offset(offset)
               .fetch();
        });

        List<String> outIds = new ArrayList<>(result.size());
        List<String> outDocs = new ArrayList<>(result.size());
        List<Map<String, Object>> outMetas = new ArrayList<>(result.size());
        for (var rec : result) {
            outIds.add(rec.value1());
            outDocs.add(rec.value2());
            JSONB meta = rec.value3();
            outMetas.add(fromJson(meta != null ? meta.data() : null));
        }
        // RDR-169 G5: surface address triple additively as parallel lists (source_uri opt-in)
        return withSensitives(tenant, collection, enrichGetEnvelope(tenant, collection,
            new LinkedHashMap<>(Map.of("ids", outIds, "documents", outDocs, "metadatas", outMetas)),
            includeSourceUri), excludeSensitive);
    }

    /**
     * The {@code where} condition of the two where-taking get routes ({@link #getWhere}, {@link #getAllMetadata}),
     * both branches of each (nexus-u9dc5, the route (c) half, RDR-236 Phase 3). Every key {@link ManifestLabelStage}
     * answers leaves the chunk-row comparison and is judged per OWNING DOCUMENT from the catalog by {@code
     * nexus.manifest_admits_chunk} (vectors-051): the chunk is admitted when any live owner's own value passes, and a
     * chunk with no live owner is judged on its own row, as the stage judges a hit with no manifest row. The
     * predicates are compiled by {@link ManifestPushdown#ofExact}, the form route (b) runs, so every operator is
     * answered on every key. A key outside the answered set (a chunk key such as {@code source_key} or {@code
     * content_hash}) is the {@link #metadataCondition} comparison on the row, unchanged.
     *
     * <p>Why evaluate and not refuse. After RDR-236 Phase 4 Step 1 the writers stop stamping the document keys and the
     * position labels on the shared row, and a {@code where} on one of them read from the row would return nothing
     * and say nothing. A split that the stage refuses (an unknown operator, a non-scalar operand) is a 400 here as on
     * the searches.
     *
     * <p>The same condition serves {@code includeNonLive}: that mode skips only the liveness predicate, so it still
     * answers a key per owning document, and a chunk whose owners are all tombstoned is judged on its own row.
     */
    static org.jooq.Condition getWhereCondition(DimTables.ChunkTable ch, Map<String, Object> where) {
        return getWhereCondition(ch, where, Gate3.never(), null);
    }

    /**
     * {@link #getWhereCondition(DimTables.ChunkTable, Map)} for the one collection {@code collection} (RDR-229 P3.5c): from gate 3
     * the manifest function is handed the collection's label (the request's, a constant of the plan) in place of the chunk row's
     * own name column, which a one-row rename leaves stale; before it the function reads the row's name as before.
     */
    static org.jooq.Condition getWhereCondition(DimTables.ChunkTable ch, Map<String, Object> where, Gate3 gate3,
                                                String collection) {
        if (where == null || where.isEmpty()) {
            return DSL.trueCondition();
        }
        ManifestLabelStage.Split split = ManifestLabelStage.split(where);
        org.jooq.Condition cond = DSL.trueCondition();
        Map<String, Object> rest = split.rest();
        if (rest != null) {
            for (Map.Entry<String, Object> e : rest.entrySet()) {
                cond = cond.and(metadataCondition(ch.metadata(), e.getKey(), e.getValue()));
            }
        }
        if (split.active()) {
            cond = cond.and(manifestAdmitsCondition(ch, ManifestPushdown.ofExact(split.labels()),
                DSL.val(collection)));
        }
        return cond;
    }

    /**
     * {@code EXISTS (SELECT 1 FROM nexus.manifest_admits_chunk(tenant, collection, chash, metadata, NULL, path) WHERE
     * admitted)} over the row of {@code ch}. The function is a one-row SQL function called in FROM so that it
     * inlines, as {@code nexus.chunk_live_owners} does: the bound path is then a constant of the plan, the guards of
     * the keys it does not name fold away and the jsonpath is parsed once, not per chunk.
     */
    private static org.jooq.Condition manifestAdmitsCondition(DimTables.ChunkTable ch, ManifestPushdown.Plan plan,
                                                               Field<String> collectionArg) {
        Field<byte[]> rawChash = ch.table().field("chash", byte[].class);
        var admits = MANIFEST_ADMITS_CHUNK.call(ch.tenantId(), collectionArg, rawChash, ch.metadata(),
            DSL.val((JSONB) null, SQLDataType.JSONB), DSL.val(plan.jsonPath()));
        return DSL.exists(DSL.selectOne().from(admits).where(admits.ADMITTED));
    }

    /**
     * The superset driver of the LIVE get reads (nexus-u9dc5 review r1, the cost remedy): for a positive {@code $eq} or
     * {@code $in} on {@code title} or {@code source_author}, a conjunct that lets PostgreSQL start from the catalog
     * (hundreds of documents) instead of testing {@link #manifestAdmitsCondition} on every chunk (tens of thousands):
     *
     * <pre>chash IN (SELECT m.chash FROM catalog_document_chunks m JOIN catalog_documents d ON ...
     *               WHERE m.tenant_id = ? AND m.collection = ? AND d.deleted_at IS NULL
     *                 AND (d.title IN (?...) OR d.title !~ '\S'))</pre>
     *
     * <p>It may admit more than the function keeps, never less, and the function stays the exact judge. For a chunk
     * with a live owner the function takes the owner's {@code title} (or {@code author}) when it is not blank and the
     * chunk row's value otherwise, so an owner can pass only if its own value is one of the operands or is blank. The
     * blank owners are kept in the driver because their answer is the row's, which the driver cannot see. A chunk with
     * no live owner is judged on its own row by the function, and the live reads never return one
     * ({@link #liveChunksCondition}); the physical-scan mode does, so it takes no driver, and neither does a where that
     * names neither key positively. The operands compare by their text, as {@link ManifestPushdown#exactPath} does
     * ({@code String.valueOf}); an operand with a NUL, which PostgreSQL text cannot hold, takes no driver.
     */
    static org.jooq.Condition manifestDriverCondition(DimTables.ChunkTable ch, String tenant, String collection,
                                                      Map<String, Object> where) {
        return manifestDriverCondition(ch, tenant, collection, where, Gate3.never());
    }

    /** {@link #manifestDriverCondition(DimTables.ChunkTable, String, String, Map)} that reads the manifest by collection id once {@code gate3} holds (RDR-229 P3.5c). */
    static org.jooq.Condition manifestDriverCondition(DimTables.ChunkTable ch, String tenant, String collection,
                                                      Map<String, Object> where, Gate3 gate3) {
        if (where == null || where.isEmpty()) {
            return DSL.trueCondition();
        }
        Field<byte[]> rawChash = ch.table().field("chash", byte[].class);
        org.jooq.Condition cond = DSL.trueCondition();
        java.util.Set<String> driven = new java.util.HashSet<>();
        for (ManifestLabelStage.Predicate p : ManifestLabelStage.split(where).labels()) {
            Field<String> column = switch (p.key()) {
                case "title" -> CATALOG_DOCUMENTS.TITLE;
                case "source_author" -> CATALOG_DOCUMENTS.AUTHOR;
                default -> null;
            };
            if (column == null || !("$eq".equals(p.operator()) || "$in".equals(p.operator()))) {
                continue;
            }
            List<String> values = new ArrayList<>();
            if ("$in".equals(p.operator())) {
                if (!(p.operand() instanceof List<?> items)) {
                    continue;
                }
                for (Object item : items) {
                    values.add(String.valueOf(item));
                }
            } else {
                values.add(String.valueOf(p.operand()));
            }
            if (values.isEmpty() || values.stream().anyMatch(v -> v.indexOf('\u0000') >= 0) || !driven.add(p.key())) {
                continue;
            }
            org.jooq.Condition ownValue = column.in(values)
                .or(DSL.coalesce(column, "").notLikeRegex("\\S"));
            cond = cond.and(rawChash.in(
                DSL.select(CATALOG_DOCUMENT_CHUNKS.CHASH)
                   .from(CATALOG_DOCUMENT_CHUNKS)
                   .join(CATALOG_DOCUMENTS)
                       .on(CATALOG_DOCUMENTS.TENANT_ID.eq(CATALOG_DOCUMENT_CHUNKS.TENANT_ID)
                           .and(CATALOG_DOCUMENTS.TUMBLER.eq(CATALOG_DOCUMENT_CHUNKS.DOC_ID)))
                   .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(tenant)
                       .and(IdOnly.collectionIs(tenant, CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, collection))
                       .and(CATALOG_DOCUMENTS.DELETED_AT.isNull())
                       .and(ownValue))));
        }
        return cond;
    }

    /** Backward-compat 5-arg overload of {@link #getWhere} (source_uri not included). */
    public Map<String, Object> getWhere(String tenant, String collection,
                                        Map<String, Object> where,
                                        int limit, int offset) {
        return getWhere(tenant, collection, where, limit, offset, false);
    }

    /**
     * Upper bound on rows a single {@link #getAllMetadata} call will return.
     * Above this, the caller (indexer staleness-cache build) falls back to
     * paginated {@code /v1/vectors/get} rather than the server materializing
     * an unbounded response in memory.
     */
    public static final int GET_ALL_METADATA_MAX_ROWS = 200_000;

    /**
     * Batch cap for the ownersByChash IN-clause join — bounds the
     * per-query bind-parameter budget. Rehomed from
     * ChromaQuotaValidator.MAX_RECORDS_PER_WRITE at RDR-155 P4b P0e
     * (same own-the-constant precedent as RemapRepository.MAX_BATCH):
     * the value is a generic bind-param ceiling, not a Chroma quota,
     * and ChromaQuotaValidator deletes with the chroma trio at P2-J.
     */
    public static final int SOURCE_URI_JOIN_BATCH = 300;

    /**
     * Fetch ids + metadata for EVERY chunk in *collection* in ONE round trip
     * (nexus-duoak follow-up: staleness-cache-build phase). No {@code
     * documents} column (staleness only needs metadata: {@code
     * chunk_text_hash}, spans, {@code doc_id}) and no LIMIT/OFFSET — this
     * collapses the ``ceil(chunk_count / 300)`` client round trips
     * {@code build_staleness_cache}'s paginated {@code /v1/vectors/get} loop
     * pays (measured: ~113s of the phase's ~116s total on this repo's own
     * 24k-chunk {@code code__} collection) into ONE Postgres query + ONE
     * HTTP response. Same rationale as the catalog {@code update_many}/
     * {@code delete_many} batch endpoints: server-to-Postgres round trips
     * are same-process and cheap; client-to-server round trips pay real
     * network latency each time.
     *
     * <p>A {@code where} on a key {@link ManifestLabelStage} answers is judged per owning document from the catalog
     * (nexus-u9dc5, {@link #getWhereCondition}); any other key is compared on the chunk row.
     *
     * <p>Capped at {@value #GET_ALL_METADATA_MAX_ROWS} rows — above that the
     * caller should fall back to the paginated path rather than have the
     * server materialize an unbounded result set in memory. Throws {@link
     * IllegalStateException} when the cap is exceeded (fail loud, not a
     * silent truncation — a caller silently getting a partial staleness
     * cache would treat un-fetched rows as "unknown", which the existing
     * cache-miss contract already treats as safely stale-and-reindex, but
     * silently truncating without signaling would hide that this fast path
     * degraded).
     */
    public Map<String, Object> getAllMetadata(String tenant, String collection,
                                              Map<String, Object> where) {
        return getAllMetadata(tenant, collection, where, false);
    }

    /**
     * {@link #getAllMetadata(String, String, Map)} with the RDR-192 Step 5
     * amendment (nexus-wbfpw.10, Sam 2026-09-27: split inventory from liveness)
     * physical-scan mode. {@code includeNonLive=true} skips {@link
     * #liveChunksCondition} — the {@code nx t3 gc} orphan-candidate listing and
     * {@code --force}'s T3 orphan cleanup (RDR-192 amendment call sites) must
     * enumerate every physically stored chunk matching {@code where}, owned or
     * not; a manifest owner living elsewhere is exactly the "orphan" shape both
     * exist to find. Ids + metadata only, unchanged either way — this method
     * never returns {@code documents}.
     */
    public Map<String, Object> getAllMetadata(String tenant, String collection,
                                              Map<String, Object> where,
                                              boolean includeNonLive) {
        int dim = dimForCollection(tenant, collection);
        DimTables.ChunkTable ch = DimTables.CHUNKS.get(dim);
        int cap = getAllMetadataMaxRows;
        org.jooq.Condition finalCond = chunkScope(ch, tenant, collection)
            .and(getWhereCondition(ch, where, gate3, collection));
        org.jooq.Condition driver = includeNonLive
            ? DSL.trueCondition()
            : manifestDriverCondition(ch, tenant, collection, where, gate3);
        var result = tenantScope.withTenant(tenant, ctx -> {
            // nexus-u9dc5: a custom plan per execution (see getWhereCondition).
            PgSession.setSearchPlanCacheMode(ctx);
            // nexus-8j1zx: exclude tombstoned docs' chunks (RDR-156 Decision 6);
            // this staleness-cache-build read was structurally invisible to the
            // nexus-3ck2g searchWithTokens/hybridSearch fix and its gate.
            // includeNonLive (nexus-wbfpw.10) deliberately skips this predicate —
            // see the method javadoc.
            org.jooq.Condition scanCond = includeNonLive
                ? finalCond
                : finalCond.and(liveChunksCondition(ctx, ch)).and(driver);
            return ctx.select(ch.chash(), ch.metadata())
               .from(ch.table())
               .where(scanCond)
               .orderBy(ch.chash().asc())
               .limit(cap + 1)
               .fetch();
        });

        if (result.size() > cap) {
            throw new IllegalStateException(
                "getAllMetadata: collection '" + collection + "' has more than "
                + cap + " matching rows; caller must fall "
                + "back to paginated /v1/vectors/get");
        }

        List<String> outIds = new ArrayList<>(result.size());
        List<Map<String, Object>> outMetas = new ArrayList<>(result.size());
        for (var rec : result) {
            outIds.add(rec.value1());
            JSONB meta = rec.value2();
            outMetas.add(fromJson(meta != null ? meta.data() : null));
        }
        return new LinkedHashMap<>(Map.of("ids", outIds, "metadatas", outMetas));
    }

    /**
     * List the collections visible to {@code tenant} (RDR-155 P4a.2,
     * bead nexus-1k8s1).
     *
     * <p><strong>RDR-191 Phase 4 (nexus-o8dil.16/.18, D1 semantic hazard):</strong> before
     * the chunks_384/768/1024 unification this was a three-way {@code UNION} across three
     * physically distinct tables — table membership alone was the (implicit) dim filter, so
     * no row could be counted twice. Now every dim's chunk rows live in the SAME
     * {@code nexus.chunks} table, so the old three-leg UNION would triple-count: each
     * collection's rows would surface once per UNION leg regardless of which
     * {@code embedding_<dim>} column is actually populated. Collapsed to a SINGLE
     * {@code SELECT DISTINCT collection} scan instead of adding a per-leg
     * {@code embedding_<dim> IS NOT NULL} guard — a collection name is already
     * dim-homogeneous (every chunk row under one collection name carries the same
     * populated embedding column; {@link #dimForCollection} is the single dispatch
     * authority), so {@code collection} identity alone is sufficient to de-duplicate
     * without ever needing to look at which embedding column is non-null. RLS scopes
     * the scan to the tenant's rows, so a foreign tenant's collections are invisible
     * (no existence leak) — same guarantee as before.
     *
     * @return Chroma-style envelope {@code [{"name": ...}, ...]}, name ascending
     */
    public List<Map<String, Object>> listCollections(String tenant) {
        var names = tenantScope.withTenant(tenant, ctx ->
            listCollectionsQuery(ctx, tenant, gate3).fetch());
        List<Map<String, Object>> out = new ArrayList<>(names.size());
        for (var rec : names) {
            out.add(Map.of("name", rec.value1()));
        }
        return out;
    }

    /**
     * The statement {@link #listCollections} runs, apart from running it, so a test can read its plan.
     *
     * <p>RDR-225 (nexus-41sfa): {@code SELECT DISTINCT collection FROM nexus.chunks} scans every row of every
     * leaf the tenant owns (a sequential scan plus a hash aggregate on each: 20 to 27 ms at 21.8k rows against
     * 0.18 ms for this shape, T2 {@code nexus/rdr225-partition-pruning-census-2026-10-08}). This reads the
     * registry instead, one row per collection, and asks {@code chunks} only whether the collection holds at
     * least one row, keyed on the full composite key {@code (tenant_id, collection, embedding_model)} so the
     * probe is an index lookup in the one leaf of the collection's model and tenant.
     *
     * <p>Same result set as the scan: every chunk row carries a registry row under the validated composite
     * foreign key {@code chunks_collection_fk (tenant_id, collection, embedding_model) ->
     * catalog_collections (tenant_id, name, embedding_model)} (vectors-030 step 7.5), so a collection that holds
     * chunks always has a registry row, and the probe finds its chunks through the same three columns. A
     * registered collection with no chunk row is still absent, as before. The tenant predicate is explicit
     * (it is also the RLS scope) so the registry read is bounded to the tenant's rows by its key.
     */
    static org.jooq.Select<? extends org.jooq.Record1<String>> listCollectionsQuery(DSLContext ctx, String tenant) {
        return listCollectionsQuery(ctx, tenant, Gate3.never());
    }

    /**
     * {@link #listCollectionsQuery(DSLContext, String)} whose chunk probe joins the registry row by {@code collection_id} once
     * {@code gate3} holds (RDR-229 P3.5c); the registry's label is what it lists either way.
     */
    static org.jooq.Select<? extends org.jooq.Record1<String>> listCollectionsQuery(DSLContext ctx, String tenant,
                                                                                    Gate3 gate3) {
        return ctx.selectDistinct(CATALOG_COLLECTIONS.NAME)
            .from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant))
            .and(DSL.exists(ctx.selectOne().from(CHUNKS)
                .where(CHUNKS.TENANT_ID.eq(CATALOG_COLLECTIONS.TENANT_ID))
                .and(CHUNKS.COLLECTION_ID.eq(CATALOG_COLLECTIONS.COLLECTION_ID))
                .and(CHUNKS.EMBEDDING_MODEL.eq(CATALOG_COLLECTIONS.EMBEDDING_MODEL))))
            .orderBy(CATALOG_COLLECTIONS.NAME);
    }

    /**
     * Metadata-scoped combined search (RDR-156 P4, Decision 5, bead nexus-70r3c.15/joesk).
     *
     * <p>Unifies the {@code query} MCP tool's catalog-aware-routing dance into one
     * planner-optimizable statement: calls {@code nexus.search_metadata_scoped_<dim>}
     * (catalog-006) which joins {@code chunks_<dim> ⋈ catalog_document_chunks ⋈
     * catalog_documents}, filters by the catalog metadata dimensions (NULL = skip),
     * tombstone-filters, and ranks by cosine distance. The query vector is embedded
     * server-side and passed as a function ARGUMENT so the HNSW index engages
     * (Finding 5a). {@code runCombinedQuery} applies {@code SET LOCAL
     * hnsw.iterative_scan='relaxed_order'} — the same filtered-ANN setting
     * {@link #search}/{@link #hybridSearch} use; the inlinable SQL function has no
     * in-function selectivity switch (kept inlinable by decision). NOTE: this alone does
     * NOT tune {@code hnsw.max_scan_tuples}, so the Finding-5b narrow/distant scoped
     * under-return ceiling is not yet fully defended — tracked separately (nexus-0zcn9);
     * the production-scale recall gate is owned by conexus xr7.8.9.
     *
     * <p>Returns the document tumbler as {@code id} (document-level retrieval). A
     * document with multiple matching chunks can appear more than once; consumer-side
     * de-duplication (keep best distance per id) is the {@code query}-tool repoint's
     * responsibility, not this method's.
     *
     * <p>nexus-889ff extends the catalog dance coverage so the {@code query}-tool repoint
     * can fully collapse: {@code subtree} is a tumbler-prefix scope; {@code where} is a
     * chunk-metadata equality map (JSONB containment); {@code author} is matched
     * case-insensitively as a SUBSTRING (ILIKE) — mirroring {@code query()}'s
     * {@code author.lower() IN} semantics, not exact equality. Each returned row also
     * carries the MATCHED chunk's {@code chash} (audit HIGH: the repoint populates the
     * RDR-086 {@code chunk_text_hash} from it).
     *
     * @param contentType catalog content_type filter; null = no filter
     * @param author      catalog author SUBSTRING filter (ILIKE); null = no filter
     * @param year        catalog year filter; null = no filter
     * @param corpus      catalog corpus filter; null = no filter
     * @param subtree     tumbler-prefix scope — DESCENDANTS only (root-exclusive, matching
     *                    {@code cat.descendants()}); also filters alias rows; null = no filter
     * @param where       predicates; null/empty = no filter. Every key {@link ManifestLabelStage} answers (a
     *                    document key or a label key: {@code source_author}, {@code title}, {@code section_type},
     *                    {@code bib_year}, {@code indexed_at} and the rest), with any operator, is answered per
     *                    OWNING DOCUMENT from the catalog manifest (nexus-6pfgb.41, nexus-qpt52, {@link
     *                    #routeBWhere}); every other key is JSONB containment on the chunk row, as before
     */
    /** 8-arg back-compat (nexus-889ff): delegates with null subtree/where; discards tokens. */
    public List<Map<String, Object>> searchMetadataScoped(
            String tenant, String queryText, List<String> collectionNames,
            String contentType, String author, Integer year, String corpus, int nResults) {
        return searchMetadataScoped(tenant, queryText, collectionNames, contentType, author,
                                    year, corpus, null, null, nResults);
    }

    /** Full metadata-scoped search with subtree + where (nexus-889ff); discards the token count. */
    public List<Map<String, Object>> searchMetadataScoped(
            String tenant, String queryText, List<String> collectionNames,
            String contentType, String author, Integer year, String corpus,
            String subtree, Map<String, Object> where, int nResults) {
        return searchMetadataScopedWithTokens(tenant, queryText, collectionNames, contentType,
                                              author, year, corpus, subtree, where, nResults).value();
    }

    /**
     * Token-aware sibling (bead nexus-ehc4q) of the full metadata-scoped search — returns
     * the matched rows plus the embedding token count for X-Nexus-Usage-Tokens emission.
     */
    public Tokened<List<Map<String, Object>>> searchMetadataScopedWithTokens(
            String tenant, String queryText, List<String> collectionNames,
            String contentType, String author, Integer year, String corpus,
            String subtree, Map<String, Object> where, int nResults) {
        return searchMetadataScopedWithTokens(tenant, queryText, collectionNames, contentType, author, year, corpus,
                                              subtree, where, nResults, false);
    }

    /**
     * As above with {@code sensitivity=exclude} (nexus-rfvyy.7.3, RDR-243): a chunk with a live sensitive owner is
     * dropped inside the search statement, whichever document the row is for. Every row carries {@code sensitive}.
     */
    public Tokened<List<Map<String, Object>>> searchMetadataScopedWithTokens(
            String tenant, String queryText, List<String> collectionNames,
            String contentType, String author, Integer year, String corpus,
            String subtree, Map<String, Object> where, int nResults, boolean excludeSensitive) {
        if (collectionNames == null || collectionNames.isEmpty()) {
            return new Tokened<>(List.of(), 0L);
        }
        if (nResults < 1) {
            throw new IllegalArgumentException("nResults must be >= 1, got " + nResults);
        }
        // RDR-204 Phase 2 fix round (nexus-ft04v.16 fix round, C1): drop any
        // unregistered name before the homogeneity checks rather than aborting the
        // whole fan-out — see registeredSurvivors' own javadoc.
        List<String> skippedCollections = new ArrayList<>();
        collectionNames = registeredSurvivors(tenant, collectionNames, "searchMetadataScopedWithTokens",
                                              skippedCollections);
        int dim = requireHomogeneousDim(tenant, collectionNames);
        String model = requireHomogeneousModel(tenant, collectionNames);
        EmbedResult embed = embedQuery(tenant, collectionNames.get(0), queryText, dim);
        Vector queryVec = Vector.of(embed.embeddings().get(0));
        RouteBWhere rb = routeBWhere(where);
        JSONB whereJsonb = rb.containment();
        JSONB manifestWhere = rb.manifestContainment();
        String manifestPath = rb.manifestPath();
        // RDR-229 P3.5c: gate 3 read once; from it the id twins run over all the resolved ids.
        final CollectionSelector sel = IdOnly.selector(tenantScope, tenant, collectionNames);
        String[] colls = sel.nameArray();

        org.jooq.Table<?> fn = SearchFunctions.metadataScopedFn(dim, sel, queryVec, contentType, author, year, corpus, subtree,
            whereJsonb, manifestWhere, manifestPath, nResults, model, tenant, excludeSensitive);
        var rows = runCombinedQueryWithChash(tenant, fn, nResults, rb, sel, model, true, excludeSensitive);
        return new Tokened<>(rows, embed.tokens(), skippedCollections,
                             scopedRingVector(model, embed.embeddings().get(0), collectionNames));
    }

    /**
     * nexus-4lnn1.1.7 (RDR-230, fix round 2): the vector of a metadata-, aspect- or graph-hop-scoped search and the
     * collection it may enter the recall canary's query ring of. Exactly one distinct collection: admitted to it.
     * Several: admitted to none ({@code null}). These routes rank only the rows that pass a metadata, aspect or link
     * predicate, so the nearest <i>filtered</i> row can sit in a collection the query is far from, and a far query
     * scores about 0.975 to 0.983 on a correct index (RDR-227): admitting by nearest row would make false reds. The
     * unfiltered fan-outs ({@link #searchWithTokens}, {@link #hybridSearchWithTokens}) keep the nearest-arm rule, which
     * sees every arm's own nearest row.
     */
    private static QueryVector scopedRingVector(String model, float[] vector, List<String> collections) {
        var distinct = new java.util.LinkedHashSet<>(collections);
        return distinct.size() == 1
            ? QueryVector.alone(model, vector, distinct.iterator().next())
            : new QueryVector(model, vector, null);
    }

    /**
     * Field allowlist for {@link #searchAspectScopedWithTokens} — the locked wire
     * contract (RDR-156 Decision 5, bead nexus-ubnwk), identical in this Java set, the
     * SQL function's CASE expression (vectors-008-aspect-scoped.xml), the Python
     * client's {@code ASPECT_SCOPED_FIELD_ALLOWLIST}, and the MCP tool's docstring.
     * FIVE columns, NOT the seven {@code aspects-001-baseline.xml} originally defined
     * as TEXT: {@code extras} and {@code salient_sentences} were converted TEXT ->
     * jsonb by {@code aspects-003-type-hygiene.xml}, so a SQL CASE branch returning
     * either cannot unify with these five TEXT branches ("CASE types text and jsonb
     * cannot be matched"). Excluding them also matches the pre-existing
     * {@code AspectRepository.ALLOWED_ASPECT_COLUMNS} precedent (the RDR-089
     * operator-query fast path), which already excludes both for the identical
     * reason. round-1 review fix (code-review-expert + substantive-critic Critical):
     * this set previously still listed all seven, so {@code field="extras"} passed
     * this guard and {@link dev.nexus.service.http.VectorHandler}'s 400-check, then
     * silently fell through the SQL CASE to NULL (matches nothing, no error) instead
     * of being rejected — a correctness-silent-fallback the field allowlist exists
     * to prevent.
     */
    public static final java.util.Set<String> ASPECT_SCOPED_FIELD_ALLOWLIST = java.util.Set.of(
        "problem_formulation", "proposed_method", "experimental_datasets",
        "experimental_baselines", "experimental_results");

    /**
     * Aspect-scoped combined search (RDR-156 Decision 5, bead nexus-ubnwk).
     *
     * <p>Calls {@code nexus.search_aspect_scoped_<dim>} (vectors-008): joins
     * {@code chunks_<dim> ⋈ catalog_document_chunks ⋈ catalog_documents ⋈
     * document_aspects} (the last via {@code doc_id = tumbler}, aspects-004's backfill
     * precondition), filters by an optional aspect-field substring pattern, an optional
     * confidence floor, and the same chunk-metadata {@code where} JSONB-containment
     * predicate every sibling combined-query shape uses, then ranks by cosine distance.
     * Retires the two-step {@code search} + {@code operator_filter(source="aspects")}
     * app-side path for the case where the aspect predicate is selective: that path
     * filters AFTER the vector top-N truncation and can silently miss a distant match
     * the aspect predicate would otherwise have kept; this function applies the
     * predicate inside the same statement as the rank, so selectivity gates the scan.
     *
     * <p>A document with no {@code document_aspects} row, or whose row's {@code doc_id}
     * is still NULL (no matching {@code source_uri} at backfill time), never joins —
     * excluded by design, not a bug (aspects-004-doc-id-backfill.xml's own header).
     * {@code field} MUST be validated against {@link #ASPECT_SCOPED_FIELD_ALLOWLIST}
     * by the caller (the HTTP handler 400s on an unrecognized field before this method
     * is ever reached) — the SQL function's own CASE also falls through to NULL for an
     * unrecognized field name (matches nothing, never every row), a second, independent
     * line of defense.
     *
     * <p>Returns the document tumbler as {@code id} (document-level, like
     * {@link #searchMetadataScoped}); a document with multiple matching chunks can
     * appear more than once — consumer-side de-duplication (keep best distance per id)
     * is the Python tool's responsibility, matching every sibling combined-query shape.
     *
     * @param field         one of {@link #ASPECT_SCOPED_FIELD_ALLOWLIST}; null = no
     *                      field-text filter (confidence/where only)
     * @param pattern       substring to match (ILIKE) within {@code field}; ignored
     *                      when {@code field} is null
     * @param minConfidence aspects confidence floor (inclusive); null = no floor
     * @param where         equality predicates, split as in {@link #searchMetadataScoped}
     *                      (nexus-6pfgb.41); null/empty = no filter
     */
    public Tokened<List<Map<String, Object>>> searchAspectScopedWithTokens(
            String tenant, String queryText, List<String> collectionNames,
            String field, String pattern, Double minConfidence,
            Map<String, Object> where, int nResults) {
        return searchAspectScopedWithTokens(tenant, queryText, collectionNames, field, pattern, minConfidence, where,
                                            nResults, false);
    }

    /** As above with {@code sensitivity=exclude} (nexus-rfvyy.7.3, RDR-243); every row carries {@code sensitive}. */
    public Tokened<List<Map<String, Object>>> searchAspectScopedWithTokens(
            String tenant, String queryText, List<String> collectionNames,
            String field, String pattern, Double minConfidence,
            Map<String, Object> where, int nResults, boolean excludeSensitive) {
        if (collectionNames == null || collectionNames.isEmpty()) {
            return new Tokened<>(List.of(), 0L);
        }
        if (nResults < 1) {
            throw new IllegalArgumentException("nResults must be >= 1, got " + nResults);
        }
        if (field != null && !ASPECT_SCOPED_FIELD_ALLOWLIST.contains(field)) {
            throw new IllegalArgumentException(
                "unknown aspect field '" + field + "' - must be one of "
                + ASPECT_SCOPED_FIELD_ALLOWLIST);
        }
        // RDR-204 Phase 2 fix round (nexus-ft04v.16 fix round, C1): drop any
        // unregistered name before the homogeneity checks rather than aborting the
        // whole fan-out — see registeredSurvivors' own javadoc.
        List<String> skippedCollections = new ArrayList<>();
        collectionNames = registeredSurvivors(tenant, collectionNames, "searchAspectScopedWithTokens",
                                              skippedCollections);
        int dim = requireHomogeneousDim(tenant, collectionNames);
        String model = requireHomogeneousModel(tenant, collectionNames);
        EmbedResult embed = embedQuery(tenant, collectionNames.get(0), queryText, dim);
        Vector queryVec = Vector.of(embed.embeddings().get(0));
        RouteBWhere rb = routeBWhere(where);
        JSONB whereJsonb = rb.containment();
        JSONB manifestWhere = rb.manifestContainment();
        String manifestPath = rb.manifestPath();
        final CollectionSelector sel = IdOnly.selector(tenantScope, tenant, collectionNames);
        String[] colls = sel.nameArray();

        org.jooq.Table<?> fn = SearchFunctions.aspectScopedFn(dim, sel, queryVec, field, pattern, minConfidence, whereJsonb,
            manifestWhere, manifestPath, nResults, model, tenant, excludeSensitive);
        // countable = false: the aspect join can give one occurrence several rows (runCombinedQueryWithChash).
        var rows = runCombinedQueryWithChash(tenant, fn, nResults, rb, sel, model, false, excludeSensitive);
        return new Tokened<>(rows, embed.tokens(), skippedCollections,
                             scopedRingVector(model, embed.embeddings().get(0), collectionNames));
    }

    /**
     * Topic-scoped combined search (RDR-156 P4, Decision 5, bead nexus-70r3c.15/joesk).
     *
     * <p>Calls {@code nexus.search_topic_scoped_<dim>} (catalog-006). Topic membership is
     * CHUNK-level: {@code topic_assignments.doc_id} is a chunk chash (nexus-sa14p), so the
     * function joins {@code chunks_<dim>.chash = topic_assignments.doc_id}, live-filters,
     * and ranks by cosine distance. Returns the chunk chash as {@code id} (chunk-level,
     * matching {@link #search}). Same query-vector-as-argument + iterative_scan discipline
     * as {@link #searchMetadataScoped}.
     */
    /** Delegates to {@link #searchTopicScopedWithTokens}; discards the token count. */
    public List<Map<String, Object>> searchTopicScoped(
            String tenant, String queryText, String topicLabel, String collection, int nResults) {
        return searchTopicScopedWithTokens(tenant, queryText, topicLabel, collection, nResults).value();
    }

    /**
     * Token-aware sibling of {@link #searchTopicScoped} (bead nexus-ehc4q).
     */
    public Tokened<List<Map<String, Object>>> searchTopicScopedWithTokens(
            String tenant, String queryText, String topicLabel, String collection, int nResults) {
        return searchTopicScopedWithTokens(tenant, queryText, topicLabel, collection, nResults, false);
    }

    /** As above with {@code sensitivity=exclude} (nexus-rfvyy.7.3, RDR-243); every row carries {@code sensitive}. */
    public Tokened<List<Map<String, Object>>> searchTopicScopedWithTokens(
            String tenant, String queryText, String topicLabel, String collection, int nResults,
            boolean excludeSensitive) {
        if (collection == null || collection.isBlank()) {
            return new Tokened<>(List.of(), 0L);
        }
        if (nResults < 1) {
            throw new IllegalArgumentException("nResults must be >= 1, got " + nResults);
        }
        int dim = dimForCollection(tenant, collection);
        String model = CollectionRegistry.lookup(tenantScope, tenant, collection).embeddingModel();
        EmbedResult embed = embedQuery(tenant, collection, queryText, dim);
        Vector queryVec = Vector.of(embed.embeddings().get(0));

        // RDR-229 P3.5c: gate 3 read once; from it the collection resolves to its id and the id twin runs. A collection that
        // resolves to no id has no chunks ("a NULL id is no collection"): no rows.
        final CollectionSelector sel = IdOnly.selector(tenantScope, tenant, collection);
        if (sel.byId() && sel.idOf(collection) == null) {
            return new Tokened<>(List.of(), embed.tokens(), List.of(),
                                 QueryVector.alone(model, embed.embeddings().get(0), collection));
        }
        org.jooq.Table<?> fn = SearchFunctions.topicScopedFn(dim, sel, collection, queryVec, topicLabel, nResults, model, tenant,
            excludeSensitive);
        return new Tokened<>(runCombinedQuery(tenant, fn, nResults, excludeSensitive, List.of(collection)), embed.tokens(),
                             List.of(),
                             QueryVector.alone(model, embed.embeddings().get(0), collection));
    }

    /**
     * Graph-hop combined search (RDR-156 P4 follow-on, Decision 5, bead nexus-houg9).
     *
     * <p>Calls {@code nexus.search_graph_hop_<dim>} (catalog-007): a {@code WITH
     * RECURSIVE} BFS over {@code nexus.catalog_links} from {@code seeds} to {@code depth}
     * hops collects the reachable document set, which is joined to {@code chunks_<dim>}
     * and vector-ranked. This retires the {@code query} tool's app-side {@code follow_links}
     * dance ({@link dev.nexus.service.db.CatalogRepository#graphBFS} + per-collection
     * search + re-join). Traversal semantics mirror {@code graphBFS} exactly: seeds are
     * at depth 0 and included; {@code direction} is {@code "out"}/{@code "in"}/{@code "both"}
     * (default {@code "both"}, matching {@code Catalog.graph}); a {@code null} link type
     * follows all edge types. {@code depth} is clamped to [1,3] — the same bound graphBFS
     * applies.
     *
     * <p>Returns the document tumbler as {@code id} (document-level, like
     * {@link #searchMetadataScoped}) AND the matched chunk's {@code chash} (audit HIGH:
     * the {@code query}-repoint populates the RDR-086 {@code chunk_text_hash} from this
     * matched-chunk chash, never a per-doc manifest guess). A document with multiple
     * matching chunks can appear more than once; consumer-side de-dup is the repoint's job.
     *
     * @param seeds     seed document tumblers to traverse from
     * @param linkType  catalog link_type filter; null = follow all types
     * @param depth     BFS depth (clamped to [1,3])
     * @param direction "out" | "in" | "both"
     */
    /** Delegates to {@link #searchGraphHopWithTokens}; discards the token count. */
    public List<Map<String, Object>> searchGraphHop(
            String tenant, String queryText, List<String> seeds, List<String> collectionNames,
            String linkType, int depth, String direction, int nResults) {
        return searchGraphHop(
            tenant, queryText, seeds, collectionNames, linkType, depth, direction, null, nResults);
    }

    /** Where-filtered variant (bead nexus-7ndh3); discards the token count. */
    public List<Map<String, Object>> searchGraphHop(
            String tenant, String queryText, List<String> seeds, List<String> collectionNames,
            String linkType, int depth, String direction, Map<String, Object> where, int nResults) {
        return searchGraphHopWithTokens(
            tenant, queryText, seeds, collectionNames, linkType, depth, direction, where, nResults)
            .value();
    }

    /** No-where compatibility overload of {@link #searchGraphHopWithTokens}. */
    public Tokened<List<Map<String, Object>>> searchGraphHopWithTokens(
            String tenant, String queryText, List<String> seeds, List<String> collectionNames,
            String linkType, int depth, String direction, int nResults) {
        return searchGraphHopWithTokens(
            tenant, queryText, seeds, collectionNames, linkType, depth, direction, null, nResults);
    }

    /**
     * Token-aware sibling of {@link #searchGraphHop} (bead nexus-ehc4q).
     *
     * <p>{@code where} (bead nexus-7ndh3, RDR-156 H2 residual) is an equality map applied
     * in the post-BFS rank — the {@link #searchMetadataScoped} semantics: document and label
     * keys per owning document from the catalog (nexus-6pfgb.41), the rest as JSONB
     * containment ({@code c.metadata @> p_where}). Null or
     * empty means no filter. This retires the {@code query} tool's follow_links+where
     * app-side fallback (the {@code _skip_service} arm).
     */
    public Tokened<List<Map<String, Object>>> searchGraphHopWithTokens(
            String tenant, String queryText, List<String> seeds, List<String> collectionNames,
            String linkType, int depth, String direction, Map<String, Object> where, int nResults) {
        return searchGraphHopWithTokens(tenant, queryText, seeds, collectionNames, linkType, depth, direction, where,
                                        nResults, false);
    }

    /** As above with {@code sensitivity=exclude} (nexus-rfvyy.7.3, RDR-243); every row carries {@code sensitive}. */
    public Tokened<List<Map<String, Object>>> searchGraphHopWithTokens(
            String tenant, String queryText, List<String> seeds, List<String> collectionNames,
            String linkType, int depth, String direction, Map<String, Object> where, int nResults,
            boolean excludeSensitive) {
        if (seeds == null || seeds.isEmpty()
                || collectionNames == null || collectionNames.isEmpty()) {
            return new Tokened<>(List.of(), 0L);
        }
        if (nResults < 1) {
            throw new IllegalArgumentException("nResults must be >= 1, got " + nResults);
        }
        String dir = (direction == null || direction.isBlank()) ? "both" : direction;
        if (!dir.equals("out") && !dir.equals("in") && !dir.equals("both")) {
            throw new IllegalArgumentException(
                "direction must be 'out', 'in', or 'both', got '" + direction + "'");
        }
        int clampedDepth = Math.min(Math.max(depth, 1), 3);  // mirror graphBFS bound
        // RDR-204 Phase 2 fix round (nexus-ft04v.16 fix round, C1): drop any
        // unregistered name before the homogeneity checks rather than aborting the
        // whole fan-out — see registeredSurvivors' own javadoc.
        List<String> skippedCollections = new ArrayList<>();
        collectionNames = registeredSurvivors(tenant, collectionNames, "searchGraphHopWithTokens",
                                              skippedCollections);
        int dim = requireHomogeneousDim(tenant, collectionNames);
        String model = requireHomogeneousModel(tenant, collectionNames);
        EmbedResult embed = embedQuery(tenant, collectionNames.get(0), queryText, dim);
        Vector queryVec = Vector.of(embed.embeddings().get(0));
        RouteBWhere rb = routeBWhere(where);
        JSONB whereJsonb = rb.containment();
        JSONB manifestWhere = rb.manifestContainment();
        String manifestPath = rb.manifestPath();
        String[] seedArr = seeds.toArray(String[]::new);
        final CollectionSelector sel = IdOnly.selector(tenantScope, tenant, collectionNames);
        String[] colls = sel.nameArray();

        org.jooq.Table<?> fn = SearchFunctions.graphHopFn(dim, sel, queryVec, seedArr, linkType, clampedDepth, dir, whereJsonb,
            manifestWhere, manifestPath, nResults, model, tenant, excludeSensitive);
        var rows = runCombinedQueryWithChash(tenant, fn, nResults, rb, sel, model, true, excludeSensitive);
        return new Tokened<>(rows, embed.tokens(), skippedCollections,
                             scopedRingVector(model, embed.embeddings().get(0), collectionNames));
    }

    /**
     * RDR-204 Phase 2 fix round (nexus-ft04v.16 fix round, C1 — substantive-critic
     * Critical): partitions {@code collectionNames} into the subset actually
     * registered for {@code tenant}, DROPPING (never throwing on) any name with no
     * {@code catalog_collections} row, and returns the survivors in their original
     * order.
     *
     * <p><strong>Why drop instead of abort the whole request.</strong> Before this
     * fix, EVERY multi-collection fan-out read ({@link #searchWithTokens}, {@link
     * #hybridSearch}, and every combined-query method routed through {@link
     * #requireHomogeneousDim}/{@link #requireHomogeneousModel}) aborted the ENTIRE
     * request with {@link UnregisteredCollectionException} the instant ONE name in
     * the list had no row — a client-side collection cache (the shipped 7.37.0
     * client's is ~60s TTL) naming a just-deleted, just-renamed, or just-ghost-swept
     * collection could fail an otherwise-fully-servable corpus-wide search. An
     * unregistered collection cannot hold chunks by construction (RDR-204 Phase 1
     * requires registration before any chunk write; the delete cascade removes
     * chunks before the catalog row), so dropping it here loses no data that could
     * possibly have been returned anyway.
     *
     * <p><strong>Why this is not a single-collection change.</strong>
     * Single-collection routes ({@link #dimForCollection}, {@link
     * #searchTopicScopedWithTokens}, every write path) keep the unconditional 422 —
     * a caller explicitly addressing ONE absent collection by name is a real error,
     * not a stale-cache race in a fan-out. This helper is for multi-collection FAN-OUT
     * reads only.
     *
     * @param opLabel   a short label for the structured warning log (the calling
     *                  method's name), so a skipped-collection event is traceable to
     *                  which endpoint saw it
     * @param droppedOut mutable out-param (mirrors {@code hybridSearch}'s existing
     *                  {@code long[] tokensOut} side channel): every dropped name is
     *                  appended here, so the caller can thread it into the response
     *                  {@link Tokened#skippedCollections()} field (RDR-204 Phase 2 fix
     *                  round 2, S1). {@code null} is accepted for a caller that only
     *                  wants the survivors.
     * @throws UnregisteredCollectionException naming every dropped collection when
     *         NONE of {@code collectionNames} survive — a request that is entirely
     *         wrong must still fail loud, exactly like the single-collection case
     */
    private List<String> registeredSurvivors(String tenant, List<String> collectionNames, String opLabel,
                                             List<String> droppedOut) {
        List<String> survivors = new ArrayList<>(collectionNames.size());
        List<String> dropped = new ArrayList<>();
        for (String col : collectionNames) {
            if (CollectionRegistry.cached(tenant, col).isPresent()) {
                survivors.add(col);
                continue;
            }
            try {
                CollectionRegistry.lookup(tenantScope, tenant, col);
                survivors.add(col);
            } catch (UnregisteredCollectionException e) {
                dropped.add(col);
            }
        }
        if (!dropped.isEmpty()) {
            log.warn("event=search_skipped_unregistered_collections op={} tenant={} names={}",
                opLabel, tenant, dropped);
            if (droppedOut != null) {
                droppedOut.addAll(dropped);
            }
        }
        if (survivors.isEmpty()) {
            throw new UnregisteredCollectionException(tenant, String.join(", ", collectionNames));
        }
        return survivors;
    }

    /**
     * Validate every collection dispatches to the same dim and return it.
     * Mirrors the same-dim guard in {@link #search}.
     */
    private int requireHomogeneousDim(String tenant, List<String> collectionNames) {
        int dim = dimForCollection(tenant, collectionNames.get(0));
        for (String col : collectionNames) {
            int colDim = dimForCollection(tenant, col);
            if (colDim != dim) {
                throw new IllegalArgumentException(
                    "mixed dimensions in one combined-query call: '" + collectionNames.get(0)
                    + "' is " + dim + "-dim but '" + col + "' is " + colDim
                    + "-dim - one query vector cannot serve both spaces");
            }
        }
        return dim;
    }

    /**
     * Validate every collection dispatches to the same embedding MODEL (nexus-9y5om,
     * nexus-3l6gz): same-DIM, different-MODEL collections pass requireHomogeneousDim but
     * silently mis-embed — one query vector embedded against the FIRST collection's model
     * cannot serve a second collection's different embedding space even at equal
     * dimensionality (voyage-code-3 and voyage-context-3 are both 1024-dim).
     *
     * <p>RDR-204 Phase 2 (bead nexus-ft04v.16): reads each collection's {@code
     * catalog_collections.embedding_model} via {@link CollectionRegistry#lookup} —
     * never a segment parsed out of the collection's own name.
     *
     * <p>RDR-225 (nexus-3wh8d.13): returns the one model every collection shares, so a caller that
     * needs it (the read path's {@code embedding_model} predicate, Phase 2 Step 2) takes it from here
     * instead of resolving it a second time. The write path resolves its own collection's model in
     * {@link #upsertChunksInternal}.
     */
    private String requireHomogeneousModel(String tenant, List<String> collectionNames) {
        String model = CollectionRegistry.lookup(tenantScope, tenant, collectionNames.get(0)).embeddingModel();
        for (String col : collectionNames) {
            String colModel = CollectionRegistry.lookup(tenantScope, tenant, col).embeddingModel();
            if (!colModel.equals(model)) {
                throw new IllegalArgumentException(
                    "mixed embedding models in one combined-query call: '" + collectionNames.get(0)
                    + "' uses '" + model + "' but '" + col + "' uses '" + colModel
                    + "' - one query vector cannot serve two different embedding spaces");
            }
        }
        return model;
    }

    /**
     * Embed the query server-side, routing by {@code collection}'s model, with NO dimension
     * check: the per-collection fan-out compares the vector's width with each collection's own
     * dispatch dimension instead, so one orphaned collection is isolated rather than failing the
     * request (nexus-tu8wp.1).
     */
    private EmbedResult embedQueryRaw(String tenant, String collection, String queryText) {
        return (queryRouter != null)
                ? queryRouter.embedOneForCollectionWithUsage(tenantScope, tenant, collection, queryText)
                : queryEmbedder.embedWithUsage(List.of(queryText));
    }

    /**
     * Embed the query server-side, routing by collection; fail loud on dim mismatch.
     * Returns the embedding result including the token count so callers can propagate
     * it as a return value (bead nexus-ehc4q — no ThreadLocal side-channel).
     */
    private EmbedResult embedQuery(String tenant, String collection, String queryText, int dim) {
        EmbedResult result = embedQueryRaw(tenant, collection, queryText);
        float[] queryVec = result.embeddings().get(0);
        if (queryVec.length != dim) {
            throw new IllegalArgumentException(
                "query embedder produced a " + queryVec.length
                + "-dim vector but the collection dispatches to embedding_" + dim);
        }
        return result;
    }

    /**
     * Execute a combined-query function call under the tenant RLS scope with the
     * filtered-ANN session setting, and map the (id, content, collection, distance)
     * rows to the flat search() envelope.
     *
     * <p>{@code fn} is a jOOQ generated table-valued-function reference
     * ({@code SEARCH_<KIND>_SCOPED_<dim>.call(...)} / {@code SEARCH_GRAPH_HOP_<dim>
     * .call(...)}) built by the caller's dim-dispatch switch — the typed-DSL
     * conversion of the former caller-built SQL strings (nexus-7ndh3; retired the
     * {@code runCombinedQuery*} entries from {@code RawSqlGateTest}'s sanctioned
     * allowlist).
     */
    private List<Map<String, Object>> runCombinedQuery(
            String tenant, org.jooq.Table<?> fn, int nResults, boolean excludeSensitive, List<String> collections) {
        // search-503: a statement that hits the bound is the typed timeout, not a bare failure.
        Result<? extends Record> result = SearchStatementTimeoutException.<Result<? extends Record>>mapping(
            tenant, nResults, searchBoundMs(), collections, () -> "scoped", () -> tenantScope.withTenant(tenant, ctx -> {
            // nexus-g17tf: bound the statement so an orphaned or pathological
            // scan cancels (57014) instead of pinning xmin for hours. First, so the
            // GUC round trips below run under its network bound too (nexus-u9zkn).
            PgSession.setSearchStatementTimeout(ctx, searchBoundMs());
            PgSession.setLocal(ctx, "hnsw.iterative_scan", "relaxed_order");
            // nexus-4ktfm: crowd-out headroom — the combined-query SQL functions run
            // inside this same transaction, so the GUC governs their HNSW scans.
            PgSession.setHnswEfSearch(ctx, nResults);
            // nexus-wbfpw.47: raise the iterative-scan budget so recall holds past 95% dead.
            PgSession.setHnswScanBudget(ctx);
            // nexus-6nkn3: a custom plan per execution so the planner sees the
            // collection set's selectivity (a cached generic HNSW plan on a tiny
            // collection ran ~30s and returned EMPTY in production).
            PgSession.setSearchPlanCacheMode(ctx);
            return ctx.selectFrom(fn).fetch();
        }));
        List<Map<String, Object>> rows = new ArrayList<>(result.size());
        for (Record rec : result) {
            Map<String, Object> row = new LinkedHashMap<>();
            row.put("id",         rec.get("id", String.class));
            row.put("content",    rec.get("content", String.class));
            row.put("distance",   rec.get("distance", Double.class));
            row.put("collection", rec.get("collection", String.class));
            // RDR-169 Gap 2 remainder (bead nexus-4k1vz): additive, alongside the
            // already-nullable content -- every combined-query function this method
            // backs (search_topic_scoped_<dim>) now selects it
            // (vectors-016-combined-query-retention.xml).
            row.put("retention",  rec.get("retention", String.class));
            rows.add(row);
        }
        attachSensitive(tenant, rows, excludeSensitive);
        return rows;
    }

    /**
     * Like {@link #runCombinedQuery} but also maps the matched chunk's {@code chash}
     * column (graph-hop + metadata-scoped, bead nexus-houg9). Kept separate because the
     * topic function does not expose chash — {@code rec.get("chash", ...)} would throw.
     *
     * <p>{@code rb} (nexus-6pfgb.41) carries the route (b) manifest predicate when {@code fn} has one ({@link
     * RouteBWhere#hasManifest}): the predicate runs on the joined row inside the HNSW scan, which stops at {@code
     * hnsw.max_scan_tuples}, so a rare document or label key whose rows rank past the cap yields a SHORT page. Such a
     * statement is wrapped in {@link #exactOnUnderReturn} with {@code rerunWhenShort}, the repair route (a) applies to
     * {@code manifest_search_<dim>} (nexus-6pfgb.61), and with the bounded manifest count that skips the re-run for a
     * page that already holds every qualifying row (nexus-8ptg4, {@link #manifestQualifying}); a statement without a
     * manifest predicate runs once, as it always did. Route (b) has no cardinality router, so a short page whose
     * count shows more qualifying rows than the page holds pays one exact re-run over all the collections.
     *
     * <p>The count is {@code manifest_qualifying_hits}, which counts one row per (manifest occurrence, chunk row) pair
     * and so has the grain of a route (b) row; it applies route (a)'s {@code content_type} words, a superset of
     * route (b)'s exact ones, and none of the function's own narrowing (type, author, year, corpus, subtree, the aspect
     * join, the graph hop), so it can over-count, which only costs a re-run, and never under-counts, for a function
     * that returns at most one row per (manifest occurrence, chunk row). The aspect family does not: it inner-joins
     * {@code document_aspects} on (tenant_id, doc_id), which nothing makes unique, so a document with two aspect rows
     * yields two route (b) rows per occurrence and the count could fall below the page. Its caller passes
     * {@code countable = false}, and a short aspect page always pays the exact re-run (nexus-6pfgb.41 review r2).
     *
     * @param sel the collections (by id from gate 3, RDR-229 P3.5c), whose names also name the statement in the re-run's log line
     * @param model the collections' embedding model, for the count
     * @param countable whether {@code fn} returns at most one row per (manifest occurrence, chunk row), so the
     *        bounded count may skip the re-run; also false, through {@link RouteBWhere#countable}, for a predicate
     *        whose count could fall below the rows (a negative operator on {@code content_type}, see
     *        {@link #routeBWhere})
     */
    private List<Map<String, Object>> runCombinedQueryWithChash(
            String tenant, org.jooq.Table<?> fn, int nResults, RouteBWhere rb, CollectionSelector sel, String model,
            boolean countable, boolean excludeSensitive) {
        boolean manifestPredicate = rb.hasManifest();
        // search-503: a statement that hits the bound is the typed timeout, not a bare failure.
        Result<? extends Record> result = SearchStatementTimeoutException.<Result<? extends Record>>mapping(
            tenant, nResults, searchBoundMs(), List.of(sel.nameArray()), () -> "scoped",
            () -> tenantScope.withTenant(tenant, ctx -> {
            // nexus-g17tf: bound the statement first (see runCombinedQuery), so the GUC round
            // trips below run under its network bound too (nexus-u9zkn).
            PgSession.setSearchStatementTimeout(ctx, searchBoundMs());
            PgSession.setLocal(ctx, "hnsw.iterative_scan", "relaxed_order");
            // nexus-4ktfm: same crowd-out headroom as runCombinedQuery.
            PgSession.setHnswEfSearch(ctx, nResults);
            // nexus-wbfpw.47: raise the iterative-scan budget so recall holds past 95% dead.
            PgSession.setHnswScanBudget(ctx);
            // nexus-6nkn3: a custom plan per execution so the planner sees the
            // collection set's selectivity (a cached generic HNSW plan on a tiny
            // collection ran ~30s and returned EMPTY in production).
            PgSession.setSearchPlanCacheMode(ctx);
            return manifestPredicate
                ? exactSelectFrom(ctx, nResults, fn, null, true, tenant, String.join(",", sel.names()),
                                  countable && rb.countable()
                                      ? manifestQualifying(ctx, sel, new WherePlan(rb.containment(), null,
                                                                                     rb.manifest(), excludeSensitive),
                                                                          model, tenant,
                                                                          false, null)
                                      : null)
                : ctx.selectFrom(fn).fetch();
        }));
        List<Map<String, Object>> rows = new ArrayList<>(result.size());
        for (Record rec : result) {
            Map<String, Object> row = new LinkedHashMap<>();
            row.put("id",         rec.get("id", String.class));
            row.put("content",    rec.get("content", String.class));
            row.put("distance",   rec.get("distance", Double.class));
            row.put("collection", rec.get("collection", String.class));
            row.put("chash",      rec.get("chash", String.class));
            // RDR-169 Gap 2 remainder (bead nexus-4k1vz): additive, alongside the
            // already-nullable content -- every combined-query function this method
            // backs (search_metadata_scoped_<dim>, search_graph_hop_<dim>,
            // search_aspect_scoped_<dim>) now selects it
            // (vectors-016-combined-query-retention.xml).
            row.put("retention",  rec.get("retention", String.class));
            rows.add(row);
        }
        attachSensitive(tenant, rows, excludeSensitive);
        return rows;
    }

    /**
     * Per-collection vector statistics for {@code tenant} (RDR-156 P3, Decision 4,
     * bead nexus-70r3c.12).
     *
     * <p>Reads {@code nexus.collection_vector_stats} — the SECURITY INVOKER aggregate
     * over {@code live_chunks} — so counts are TOMBSTONE-FILTERED (a chunk whose only
     * manifest rows point to trashed documents is not counted; manifest-less note
     * chunks are). This deliberately diverges from {@link #count} under tombstones:
     * doctor/status surfaces want live counts, migration parity checks keep raw.
     *
     * <p>RLS scopes the view to the tenant's rows (security_invoker propagates the
     * caller's context through both view layers), so a foreign tenant's collections
     * are invisible — same guarantee as {@link #listCollections}.
     *
     * @return one entry per (collection, dim):
     *         {@code [{"name": ..., "dim": 384, "count": N, "last_write": "...",
     *         "content_type": ..., "owner_id": ..., "embedding_model": ...,
     *         "lifecycle_state": ...}]}, name ascending; a rename tombstone
     *         also carries {@code "superseded_by"} (nexus-4w07i). {@code last_write} is
     *         ISO-8601 with offset, or absent if null. Collections with zero live
     *         chunks do not appear (the two-arg overload adds a lifecycle filter,
     *         nexus-bc7ps). The four catalog-joined keys are ABSENT
     *         (omitted, not {@code null}-valued — same "absent means absent"
     *         convention {@code last_write} already uses above) for a collection
     *         with live vector stats but no {@code catalog_collections} row.
     *
     * <p><strong>RDR-204 Phase 2 (bead nexus-ft04v.24): catalog attributes joined
     * in, ADDITIVE.</strong> {@code content_type}/{@code owner_id}/{@code
     * embedding_model}/{@code lifecycle_state} come from a LEFT JOIN against
     * {@code nexus.catalog_collections} on {@code (tenant_id, name=collection)} —
     * LEFT, not INNER, so a collection this route already surfaced keeps
     * surfacing even without a catalog row: the client's collection cache
     * (mcp_infra.py {@code get_collection_names}) reads this exact route and its
     * population must not shrink. Both tables carry {@code FORCE ROW LEVEL
     * SECURITY} and are already tenant-scoped by the {@code nexus.tenant} GUC this
     * method sets via {@link TenantScope#withTenant}; the explicit
     * {@code tenant_id} equality in the join condition below is belt-and-braces
     * documentation of that scoping, not a substitute for it.
     *
     * <p><strong>RDR-191 Phase 4 (nexus-o8dil.16/.18): coordinated, NO code change needed.</strong>
     * {@code nexus.collection_vector_stats}'s body is UNCHANGED by the vectors-005 repoint
     * changeset (re-created verbatim only because the CASCADE from dropping
     * chunks_384/768/1024 also dropped it and its {@code nexus.live_chunks} base view) — it
     * still {@code SELECT}s {@code tenant_id, collection, dim, count(*), max(created_at)}
     * FROM {@code live_chunks} GROUP BY {@code tenant_id, collection, dim}, so the jOOQ-
     * generated {@code CollectionVectorStats} table regenerates with identical field names/
     * types and this method's {@code COLLECTION_VECTOR_STATS.COLLECTION/DIM/CHUNK_COUNT/
     * LAST_WRITE} references keep compiling and mean the same thing. The view's own {@code dim}
     * column is now DERIVED (a {@code CASE WHEN embedding_384 IS NOT NULL THEN 384 ...} in
     * {@code live_chunks}, vectors-005-1) rather than implied by which physical table a row
     * lived in — that derivation lives entirely in SQL and is invisible from this method.
     */
    public List<Map<String, Object>> collectionStats(String tenant) {
        return collectionStats(tenant, null);
    }

    /**
     * {@link #collectionStats(String)} with a lifecycle filter (nexus-bc7ps).
     *
     * <p>{@code lifecycleFilter == null}/blank is the full inventory (every row, the
     * default: this route feeds doctor, gc, backfill and export, which must not go blind).
     * A state name is an exact match on the joined {@code lifecycle_state}, so {@code live}
     * excludes both non-live rows AND the LEFT-JOIN orphan (a collection with chunks but no
     * registry row, unreachable through the normal write path since fk-004). The value is
     * expected to have passed {@link
     * dev.nexus.service.db.CatalogRepository#normalizeLifecycleFilter} already (which also
     * folds {@code all} to {@code null}); this method does not validate.
     *
     * <p>Why the filter exists: this route is what taxonomy discovery enumerates
     * ({@code _enumerate_discoverable_collections} in the client), and a
     * {@code quarantine-<name>} collection surfaced here was fed to a parser that cannot
     * accept the prefix. Routing consumers now ask for {@code live}.
     */
    public List<Map<String, Object>> collectionStats(String tenant, String lifecycleFilter) {
        // RDR-229 P3.5c: gate 3 read once; from it the view joins the registry by the id its trailing collection_id column carries
        // (vectors-077-82: the view's collection is already the registry's label of that id) and the wire stays byte-identical
        // (linda Q4, revised 2026-12-05 for P4.1): superseded_by is derived from superseded_by_id as the registry routes derive it
        // (CollectionIdReads.successor), so a retired tombstone with no successor reports the fixed marker, not a dead label.
        final boolean byId = gate3.holds();
        org.jooq.Condition lifecycleCond = lifecycleCondition(lifecycleFilter);
        long statsStartNanos = System.nanoTime();
        var result = tenantScope.withTenant(tenant, ctx -> {
            // nexus-mz9jv: the view's inflated cost estimate trips JIT, 190 to 270 ms of compilation for a
            // statement whose executor time is milliseconds.
            PgSession.disableJit(ctx);
            return ctx.select(COLLECTION_VECTOR_STATS.COLLECTION, COLLECTION_VECTOR_STATS.DIM,
                       COLLECTION_VECTOR_STATS.CHUNK_COUNT, COLLECTION_VECTOR_STATS.LAST_WRITE,
                       CATALOG_COLLECTIONS.CONTENT_TYPE, CATALOG_COLLECTIONS.OWNER_ID,
                       CATALOG_COLLECTIONS.EMBEDDING_MODEL, CATALOG_COLLECTIONS.LIFECYCLE_STATE,
                       COLLECTION_VECTOR_STATS.STORED_COUNT,
                       CollectionIdReads.successor(gate3),
                       CATALOG_COLLECTIONS.SUPERSEDED_BY_ID,
                       CATALOG_COLLECTIONS.COLLECTION_ID, COLLECTION_VECTOR_STATS.COLLECTION_ID)
               .from(COLLECTION_VECTOR_STATS)
               .leftJoin(CATALOG_COLLECTIONS)
               .on(CATALOG_COLLECTIONS.TENANT_ID.eq(COLLECTION_VECTOR_STATS.TENANT_ID)
                   .and(byId ? CATALOG_COLLECTIONS.COLLECTION_ID.eq(COLLECTION_VECTOR_STATS.COLLECTION_ID)
                             : CATALOG_COLLECTIONS.NAME.eq(COLLECTION_VECTOR_STATS.COLLECTION)))
               .where(lifecycleCond)
               .orderBy(COLLECTION_VECTOR_STATS.COLLECTION.asc(), COLLECTION_VECTOR_STATS.DIM.asc())
               .fetch();
        });
        log.info("event=vector_stats variant=full rows={} lifecycle={} query_ms={}", result.size(),
                 lifecycleFilter, (System.nanoTime() - statsStartNanos) / 1_000_000L);
        List<Map<String, Object>> out = new ArrayList<>(result.size());
        for (var rec : result) {
            Map<String, Object> row = new java.util.LinkedHashMap<>();
            row.put("name",  rec.value1());
            row.put("dim",   rec.value2());
            row.put("count", rec.value3());
            // RDR-192 Step 5 amendment (nexus-wbfpw.10): count is the live(c) count,
            // stored_count every stored chunk, live or not. A row exists for every
            // collection that physically holds chunks, so an inventory reader asks
            // stored_count whether a collection is empty; a routing reader asks count.
            row.put("stored_count", rec.value9());
            var lastWrite = rec.value4();
            if (lastWrite != null) {
                row.put("last_write", lastWrite.toString());
            }
            // RDR-204 P2.4: absent (omitted), not null-valued, when the LEFT JOIN
            // found no catalog_collections row — same convention last_write uses
            // above for its own "value not present" case.
            String contentType    = rec.value5();
            String ownerId        = rec.value6();
            String embeddingModel = rec.value7();
            String lifecycleState = rec.value8();
            if (contentType != null) {
                row.put("content_type", contentType);
            }
            if (ownerId != null) {
                row.put("owner_id", ownerId);
            }
            if (embeddingModel != null) {
                row.put("embedding_model", embeddingModel);
            }
            if (lifecycleState != null) {
                row.put("lifecycle_state", lifecycleState);
            }
            // nexus-4w07i: present only on a rename tombstone, so a client can
            // tell a retired name from a live one without a second route.
            String supersededBy = rec.value10();
            if (supersededBy != null && !supersededBy.isEmpty()) {
                row.put("superseded_by", supersededBy);
            }
            // RDR-229 P4.1 A8 (ledger L1): the row's identity and, on a tombstone, its successor's, so a client keys a row by id and two
            // rows of one label are two rows. Omitted when null, as the columns above: a collection with no registry row has the view's id.
            Long registryId = rec.value12() != null ? rec.value12() : rec.value13();
            if (registryId != null) {
                row.put("collection_id", registryId);
            }
            if (rec.value11() != null) {
                row.put("superseded_by_id", rec.value11());
            }
            out.add(row);
        }
        return out;
    }

    /**
     * The lifecycle predicate of the stats and routing listings (nexus-bc7ps, nexus-4w07i). {@code null} or
     * blank is no filter. nexus-4w07i: a rename keeps the old name's row as a tombstone
     * (superseded_by = the new name) with lifecycle_state still 'live', so the routing view excluded nothing
     * for it. A tombstone that holds chunks (a stale writer, say) was then a search target under a retired
     * name. 'live' here is the ROUTING view, so it also requires the row not be superseded; an empty string is
     * the column's "not superseded" value, as NULL is.
     */
    private static org.jooq.Condition lifecycleCondition(String lifecycleFilter) {
        org.jooq.Condition byState = (lifecycleFilter == null || lifecycleFilter.isBlank())
            ? org.jooq.impl.DSL.noCondition()
            : CATALOG_COLLECTIONS.LIFECYCLE_STATE.eq(lifecycleFilter);
        // a tombstone is the row that names a successor: by id alone from the latch, by both columns before it (RegistryLive, the one definition)
        return "live".equals(lifecycleFilter) ? byState.and(dev.nexus.service.db.RegistryLive.ofRegistry()) : byState;
    }

    /**
     * The routing listing, {@code GET /v1/vectors/stats?fields=routing} (nexus-mz9jv): the collections a
     * routing consumer (a corpus resolver, a sibling lookup, a name parser) may search, read from
     * {@code catalog_collections} alone. Every field a router reads is a catalog column, so this never
     * touches the chunk rows' liveness, which is what makes {@link #collectionStats} cost 100 to 560 ms at
     * a 75,000-chunk tenant; 0.8 ms measured (T2 {@code nexus/search-latency-root-cause-2026-10-08}).
     *
     * <p>Same collection population as {@link #collectionStats}: a collection appears iff it physically
     * holds at least one chunk row (the stats view is one row per collection and dim that holds chunks),
     * tested by an {@code EXISTS} on {@code (tenant_id, collection, embedding_model)}, the key of the chunks
     * table's partition leaf and of its foreign key to the registry ({@link #listCollectionsQuery}). The
     * {@code lifecycleFilter} is the stats route's, with the same rename-tombstone rule. A registered
     * collection with no chunk is absent, as it is from the stats route.
     *
     * <p>Row shape, a subset of a stats row: {@code name}, and from the registry {@code content_type},
     * {@code owner_id}, {@code embedding_model}, {@code lifecycle_state}, plus {@code superseded_by} on a
     * rename tombstone. A column that is null is omitted, as in a stats row. There is no {@code dim},
     * {@code count}, {@code stored_count} or {@code last_write}: those need the liveness scan, and a caller
     * that needs them asks for the full route. The absence of {@code count} is also how a client tells this
     * answer from an old engine's full rows.
     */
    public List<Map<String, Object>> collectionRouting(String tenant, String lifecycleFilter) {
        final boolean byId = gate3.holds();   // RDR-229 P3.5c: read once; the registry joins the chunk probe by id from gate 3
        org.jooq.Condition lifecycleCond = lifecycleCondition(lifecycleFilter);
        long routingStartNanos = System.nanoTime();
        var result = tenantScope.withTenant(tenant, ctx ->
            ctx.select(CATALOG_COLLECTIONS.NAME, CATALOG_COLLECTIONS.CONTENT_TYPE, CATALOG_COLLECTIONS.OWNER_ID,
                       CATALOG_COLLECTIONS.EMBEDDING_MODEL, CATALOG_COLLECTIONS.LIFECYCLE_STATE,
                       CollectionIdReads.successor(gate3), CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, CATALOG_COLLECTIONS.COLLECTION_ID)
               .from(CATALOG_COLLECTIONS)
               .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant))
               .and(DSL.exists(ctx.selectOne().from(CHUNKS)
                   .where(CHUNKS.TENANT_ID.eq(CATALOG_COLLECTIONS.TENANT_ID))
                   .and(CHUNKS.COLLECTION_ID.eq(CATALOG_COLLECTIONS.COLLECTION_ID))
                   .and(CHUNKS.EMBEDDING_MODEL.eq(CATALOG_COLLECTIONS.EMBEDDING_MODEL))))
               .and(lifecycleCond)
               .orderBy(CATALOG_COLLECTIONS.NAME.asc())
               .fetch());
        log.info("event=vector_stats variant=routing rows={} lifecycle={} query_ms={}", result.size(),
                 lifecycleFilter, (System.nanoTime() - routingStartNanos) / 1_000_000L);
        List<Map<String, Object>> out = new ArrayList<>(result.size());
        for (var rec : result) {
            Map<String, Object> row = new java.util.LinkedHashMap<>();
            row.put("name", rec.value1());
            if (rec.value2() != null) row.put("content_type", rec.value2());
            if (rec.value3() != null) row.put("owner_id", rec.value3());
            if (rec.value4() != null) row.put("embedding_model", rec.value4());
            if (rec.value5() != null) row.put("lifecycle_state", rec.value5());
            String supersededBy = rec.value6();
            if (supersededBy != null && !supersededBy.isEmpty()) row.put("superseded_by", supersededBy);
            if (rec.value8() != null) row.put("collection_id", rec.value8());   // RDR-229 P4.1 A8 (ledger L1)
            if (rec.value7() != null) row.put("superseded_by_id", rec.value7());
            out.add(row);
        }
        return out;
    }

    /**
     * List entries in a collection (metadata only), paginated by chash ordering.
     *
     * @return Chroma-style envelope {@code {ids: List<String>, metadatas: List<Map>}}
     */
    public Map<String, Object> list(String tenant, String collection,
                                    int limit, int offset) {
        int dim = dimForCollection(tenant, collection);
        DimTables.ChunkTable ch = DimTables.CHUNKS.get(dim);
        final org.jooq.Condition scope = chunkScope(ch, tenant, collection);
        var result = tenantScope.withTenant(tenant, ctx ->
            ctx.select(ch.chash(), ch.metadata())
               .from(ch.table())
               // nexus-txcbo (found in nexus-3ck2g round-2 critique): exclude
               // tombstoned docs' chunks (RDR-156 Decision 6) — unlike the
               // get-family this needs no out-of-band chash: a plain listing
               // surfaced tombstoned content by default via
               // POST /v1/vectors/store-list (VectorHandler#handleStoreList).
               .where(scope.and(liveChunksCondition(ctx, ch)))
               .orderBy(ch.chash().asc())
               .limit(limit).offset(offset)
               .fetch());

        List<String> outIds = new ArrayList<>(result.size());
        List<Map<String, Object>> outMetas = new ArrayList<>(result.size());
        for (var rec : result) {
            outIds.add(rec.value1());
            JSONB meta = rec.value2();
            outMetas.add(fromJson(meta != null ? meta.data() : null));
        }
        return Map.of("ids", outIds, "metadatas", outMetas);
    }

    /**
     * RDR-192 Step 2 (bead nexus-wbfpw.4): the ONE SQL statement classifying every
     * chunk in a collection carrying no OWN-COLLECTION manifest row into exactly
     * one of five buckets. See {@code scripts/sql/manifest_less_census.sql}'s own
     * header comment (the SAME text, byte-for-byte, pinned by {@code
     * ManifestLessCensusSqlIdentityTest}) for the full bucket definitions and the
     * bind-parameter order. Six positional binds, in order: tenant_id,
     * collection (live_notes scope), tenant_id, collection (base scope), limit,
     * offset.
     *
     * <p>SOLE COPY (Sam's ruling 2026-09-26): the standalone script is a
     * byte-identical courtesy copy for a hand-run in psql, never a second
     * hand-maintained rendering of the same classification — no engine tag
     * carries {@code POST /v1/vectors/manifest-less-census} until the rest of
     * RDR-192 ships, so until then the production census runs this exact text
     * directly against the database, not through the route.
     *
     * <p>Flush-left on purpose: a Java text block strips only the whitespace
     * common to every content line and the closing delimiter, so keeping both
     * at column 0 here means this constant's value is exactly the standalone
     * file's bytes, with no incidental indentation to keep in sync by hand.
     */
    public static final String MANIFEST_LESS_CENSUS_SQL = """
-- SPDX-License-Identifier: AGPL-3.0-or-later
-- manifest_less_census.sql (RDR-192 Step 2, bead nexus-wbfpw.4)
--
-- Classifies every chunk in one collection that carries NO own-collection
-- catalog_document_chunks manifest row into exactly one bucket, by
-- resolving its owning document from the chunk's own metadata field
-- catalog_doc_id (falling back to doc_id when catalog_doc_id is absent
-- or empty) and treating that value as a catalog_documents.tumbler. A
-- chunk with no forward key at all is ALSO checked in reverse: whether a
-- live, note-shaped (file_path empty) catalog_documents row in this same
-- collection carries this chunk's own chash under ITS OWN metadata.doc_id.
-- That is the identical predicate nexus.catalog_document_chunks's sweep
-- ("nl3fn NOTES GUARD", CatalogRepository.java sweepChunksQuery) and the
-- client's live_note_chashes (in nexus.indexer_utils) already use to
-- recognize a live manifest-less note; this census must agree with them.
-- REVERSE TIE-BREAK (round 3 fix, both reviews Significant): more than one
-- live note-shaped document CAN reverse-match the same chash -- identical
-- current content in two separate live notes is rare but real, since
-- content-addressed storage collapses identical text to one T3 row
-- regardless of which document currently claims it as its own identity.
-- When that happens, the candidate with the FEWEST manifest rows across
-- every collection wins first (a candidate with ZERO manifest rows anywhere
-- yields the most conservative bucket, legacy-unmanifested -- the correct
-- default when true ownership is genuinely ambiguous), and the lowest
-- tumbler wins any further tie. See ManifestLessCensusIntegrationTest#
-- reverseTieBreak_prefersTheMostConservativeBucket_deterministicallyAcrossLiteralAndBoundForms.
--
-- RDR-236 PHASE 3 (nexus-6pfgb.39): THE FORWARD JOIN STAYS ON, UNCONDITIONALLY.
-- The forward key (catalog_doc_id, falling back to doc_id) lives on the
-- chunk ROW, and the RDR-236 Phase 4 sweep will remove document keys from
-- rows. Until it does, a manifest row lost AFTER the rdr192 backfill rung
-- converged leaves its chunk carrying the key, and that key is the only way to
-- name the chunk's document: the manifest-heal (nexus-8o06q) re-indexes
-- exactly such a document, so dropping the join for a tenant that has its
-- 'rdr192-manifest-backfill' completion record (a first version of this change
-- did) read those chunks no-owner and the heal found nothing to re-index.
-- Once the sweep has removed the keys the join matches nothing, by
-- construction, so it needs no gate. The census is unchanged by Phase 3.
-- PRECONDITION FOR THE SWEEP: `nx t3 census-manifest-less --all
-- --require-zero legacy-unmanifested` reads zero on the install before the
-- Phase 4 sweep (a stranded note the rung cannot heal is healed by hand, or
-- its collection stays unswept); the rdr192 rung refuses to run after the
-- sweep, because it attributes by the same row keys (pinned by
-- nexus-6pfgb.43, not here).
--
-- WHY THERE IS NO metadata ->> 'doc_id' INDEX (catalog-038 dropped in
-- round 3; mechanism corrected in round 4):
-- Structural reason first, and it is sufficient on its own: after the
-- round-3 rewrite below, the reverse predicate is not a per-row WHERE-clause
-- equality against catalog_documents anywhere in this statement.
-- metadata ->> 'doc_id' is computed once per live note in live_notes' SELECT
-- list, and the join to rev_candidates is an equality on that DERIVED
-- column, so no index on catalog_documents(metadata ->> 'doc_id') can be
-- chosen for this statement under any role. That is why
-- idx_catalog_documents_live_note_doc_id (catalog-038, never released) was
-- dropped rather than kept.
-- Why that index was not used even before the rewrite: round 2 blamed
-- bind-parameter selectivity, measured through a Testcontainers SUPERUSER
-- connection that bypasses row-level security. That was wrong. Every table
-- this statement reads carries FORCE ROW LEVEL SECURITY, and for a
-- NOSUPERUSER NOBYPASSRLS role such as nexus_svc PostgreSQL applies the
-- policy qual as a security barrier: a user qual is evaluated below it, and
-- so can become an index condition, only when every function it calls is
-- LEAKPROOF. Text equality (texteq) is leakproof, so the tenant_id and
-- physical_collection equalities in live_notes still reach
-- idx_catalog_documents_collection_live. jsonb ->> text
-- (jsonb_object_field_text) is not leakproof (pg_proc.proleakproof = false,
-- checked on PG 17), so a qual on metadata ->> 'doc_id' stays above the
-- barrier and cannot drive an expression-index scan, whether its value is a
-- literal or a bind. A superuser skips the barrier entirely, which is why
-- round 2 saw the index used. ManifestLessCensusNotesGuardIndexPlanShapeTest
-- pins both proleakproof values and the plan shape this produces.
--
-- REWRITE (round 3): the reverse lookup is no longer a per-row correlated
-- LATERAL re-scanning nexus.catalog_documents once per outer chunk (a
-- shape whose jsonb predicate cannot use an index under the barrier).
-- It is now a materialized candidate set (live_notes) computed ONCE per
-- statement execution for this tenant+collection's live note-shaped
-- documents, reduced to one deterministic candidate per chash
-- (rev_candidates, via DISTINCT ON with the tie-break above), then joined
-- into the per-chunk scan as an ordinary equality join against that small,
-- already-materialized set -- cheap regardless of RLS, because live_notes
-- now scans the live-notes population exactly once rather than once per
-- manifest-less chunk. live_notes' own WHERE clause (tenant_id,
-- physical_collection, deleted_at IS NULL) is served by the PRE-EXISTING
-- idx_catalog_documents_collection_live (catalog-003-soft-delete.xml); it
-- needs no index of its own.
-- Precedence (round-2 fix): a LIVE owner by either path beats a dead or
-- absent one. Forward wins over reverse ONLY when the forward-resolved
-- owner is itself LIVE -- the forward pointer is stamped at write time
-- to name the chunk's current owner, so it is trustworthy while that
-- owner is alive. A forward pointer to a TOMBSTONED document is stale
-- historical metadata, not evidence of true current ownership, and does
-- NOT outrank a live reverse match: production's own notes-guard
-- (sweepChunksQuery) protects that chunk today regardless of what its
-- forward pointer says, so this census must classify it the same way.
-- When forward is null or dead AND reverse also fails to resolve, the
-- dead/absent forward owner is reported as-is (dead-owner/no-owner) --
-- see the bucket CASE below.
-- OWNER REPORTING (round 4): every 'item' row names the owner the bucket
-- was computed from (owner_tumbler) and how it was found (owner_path):
--   forward  the chunk's own catalog_doc_id/doc_id names an existing
--            catalog document (live, or dead with no live reverse match);
--   reverse  the live note-shaped document whose metadata.doc_id names
--            this chash; when several do, this is the tie-break winner;
--   NULL     no owner by either path (bucket no-owner).
--
-- SOLE COPY of this statement (Sam's ruling 2026-09-26, nexus-wbfpw.4):
-- the engine route (POST /v1/vectors/manifest-less-census,
-- PgVectorRepository.MANIFEST_LESS_CENSUS_SQL) and this file execute the
-- IDENTICAL text -- ManifestLessCensusSqlIdentityTest pins them equal, so
-- there is no second copy that can drift. engine-service-v0.1.133 and
-- later carry the route; against an older engine, or to census without the
-- engine, run this file directly (psql), substituting each positional
-- placeholder below with its literal value in this exact order:
--   1. tenant_id   (text)                -- live_notes scope
--   2. collection  (text)                -- live_notes scope (physical_collection)
--   3. tenant_id   (text)                -- base scope (chunk tenant)
--   4. collection  (text)                -- base scope (chunk collection)
--   5. limit       (integer, <= 300)
--   6. offset      (integer, >= 0)
--
-- HAND-RUN PREREQUISITES (code-review finding, round 1 fix):
--   - Role: nexus_svc. nexus_diag is the only BYPASSRLS role in this
--     schema, but its grants deliberately EXCLUDE catalog_documents, so
--     it cannot even execute this join (permission denied). nexus_svc has
--     SELECT on all three joined tables but is NOSUPERUSER NOBYPASSRLS,
--     so it is fully subject to the FORCE ROW LEVEL SECURITY below.
--   - EVERY joined table (nexus.chunks, nexus.catalog_document_chunks,
--     nexus.catalog_documents) carries ENABLE + FORCE ROW LEVEL SECURITY
--     with policy tenant_id = current_setting('nexus.tenant', true). FORCE
--     RLS applies even to nexus_svc. Before running the SELECT below, in
--     THE SAME psql session, run:
--       SELECT set_config('nexus.tenant', '<tenant_id>', false);
--     The trailing false is deliberate: it sets the GUC for the whole
--     SESSION, not just the current transaction (the engine's own
--     TenantScope.stampAndRun uses the transaction-local true form,
--     which does not apply outside a single multi-statement transaction).
--     Skipping this step is SILENT, not an error: every joined table's
--     RLS policy evaluates tenant_id = NULL, which is never true, so
--     every bucket -- including unclassified -- reads 0. This is the
--     same false-zero trap this changelog tree has hit and documented
--     repeatedly (taxonomy-007-unify-centroids.xml, migration-002-
--     tenant-pk.xml, catalog-014-manifest-collection-stamp.xml, and
--     others); it is not distinguishable from a genuinely clean census by
--     this statement's output alone -- cross-check scope_chunk_total
--     below against a known-nonzero expectation before trusting a result.
--   - Finding tenant_id: nexus.service_tokens carries NO RLS (it must be
--     readable before a tenant context exists, to authenticate the
--     request that establishes one) and maps token_hash -> tenant_id, so
--     `SELECT DISTINCT tenant_id FROM nexus.service_tokens;` (as
--     nexus_svc, no set_config needed for this one query) lists every
--     tenant this deployment has ever issued a token for.
--
-- Buckets:
--   superseded            owning document is live, has manifest rows in
--                         THIS collection, none naming this chash (a
--                         lost reap).
--   legacy-unmanifested   owning document is live, has NO manifest row
--                         in any collection (a note stored before
--                         nexus-b6enc), found by a LIVE forward pointer,
--                         OR by the reverse notes-guard match when the
--                         forward pointer is null or names a TOMBSTONED
--                         document (the live reverse owner rescues the
--                         classification -- see the precedence note
--                         above; when several live reverse candidates
--                         exist, the tie-break above picks among them).
--   dead-owner            no live owner resolves by either path: the
--                         forward pointer names a tombstoned document
--                         AND no live reverse match rescues it, OR the
--                         owner is live but every manifest row it has is
--                         in another collection (the rename-COPY
--                         leftover, CatalogRepository.java ~8101-8125).
--   no-owner              catalog_doc_id/doc_id is empty or names no
--                         catalog document, AND no live note-shaped
--                         document's own metadata.doc_id names this
--                         chash either (a .nxexp import).
--   unclassified          anything else -- reported, never dropped.
--
-- Quarantine collections are refused by the caller before this text ever
-- runs (they are out of the census by construction); this statement does
-- not itself check the collection name.
--
-- RESPONSE SHAPE (round 1 fix): every row carries a row_kind discriminator
-- so this statement always returns bucket TOTALS (over the WHOLE
-- collection, computed before LIMIT/OFFSET) and scope_chunk_total (every
-- chunk this tenant+collection holds, any manifest state) even when the
-- current PAGE of itemized 'item' rows is empty -- a page-only count
-- cannot distinguish "this page is empty because the collection is
-- clean" from "this page is empty because the scope itself is wrong or
-- the RLS GUC was never set" (code-review + critic finding, round 1).
--   row_kind = 'item'  -- one row per manifest-less chunk on THIS PAGE:
--                         chash, bucket, owner_tumbler and owner_path are
--                         set (the last two NULL for no-owner, see OWNER
--                         REPORTING above); bucket_total and
--                         scope_chunk_total are NULL.
--   row_kind = 'total' -- exactly 5 rows, one per bucket, ALWAYS present
--                         regardless of paging: bucket and bucket_total
--                         are set (bucket_total is the count over the
--                         WHOLE collection, not this page); chash,
--                         scope_chunk_total and both owner columns are NULL.
--   row_kind = 'scope' -- exactly 1 row, ALWAYS present: scope_chunk_total
--                         is the count of every chunk nexus.chunks holds
--                         for this tenant+collection, any manifest state;
--                         one per chunk, however many own-collection
--                         manifest rows name its chash (identical text
--                         shared by several documents is ONE chunk row
--                         named by one manifest row per document; the
--                         own-manifest test is an anti-join, never a join,
--                         so it cannot multiply base rows; nexus-wbfpw.60);
--                         chash, bucket, bucket_total and both owner
--                         columns are NULL.
WITH live_notes AS MATERIALIZED (
    SELECT
        d2.tumbler,
        (d2.metadata ->> 'doc_id') AS doc_id_hex,
        (SELECT count(*)
           FROM nexus.catalog_document_chunks m2
          WHERE m2.tenant_id = d2.tenant_id
            AND m2.doc_id = d2.tumbler) AS total_count
    FROM nexus.catalog_documents d2
    WHERE d2.tenant_id = ?
      AND d2.physical_collection = ?
      AND d2.deleted_at IS NULL
      AND (d2.file_path IS NULL OR d2.file_path = '')
),
rev_candidates AS MATERIALIZED (
    SELECT DISTINCT ON (doc_id_hex)
           doc_id_hex, tumbler, total_count
    FROM live_notes
    WHERE doc_id_hex IS NOT NULL
    ORDER BY doc_id_hex, total_count ASC, tumbler ASC
),
base AS (
    SELECT
        encode(c.chash, 'hex') AS chash,
        NOT EXISTS (
            SELECT 1
            FROM nexus.catalog_document_chunks own_manifest
            WHERE own_manifest.tenant_id = c.tenant_id
              AND own_manifest.collection = c.collection
              AND own_manifest.chash = c.chash
        ) AS is_manifest_less,
        owner.tumbler AS owner_tumbler,
        owner.path AS owner_path,
        CASE
            WHEN owner.tumbler IS NULL THEN 'no-owner'
            WHEN owner.deleted_at IS NOT NULL THEN 'dead-owner'
            WHEN manifest_counts.total_count = 0 THEN 'legacy-unmanifested'
            WHEN manifest_counts.own_count = 0 THEN 'dead-owner'
            WHEN manifest_counts.own_count > 0 THEN 'superseded'
            ELSE 'unclassified'
        END AS bucket
    FROM nexus.chunks c
    LEFT JOIN nexus.catalog_documents fwd_owner
           ON fwd_owner.tenant_id = c.tenant_id
          AND fwd_owner.tumbler = COALESCE(
                  NULLIF(c.metadata ->> 'catalog_doc_id', ''),
                  NULLIF(c.metadata ->> 'doc_id', ''))
    LEFT JOIN rev_candidates rc
           ON rc.doc_id_hex = encode(c.chash, 'hex')
    CROSS JOIN LATERAL (
           SELECT
               CASE WHEN fwd_owner.tumbler IS NOT NULL AND fwd_owner.deleted_at IS NULL
                    THEN fwd_owner.tumbler
                    WHEN rc.tumbler IS NOT NULL
                    THEN rc.tumbler
                    ELSE fwd_owner.tumbler
               END AS tumbler,
               CASE WHEN fwd_owner.tumbler IS NOT NULL AND fwd_owner.deleted_at IS NULL
                    THEN NULL
                    WHEN rc.tumbler IS NOT NULL
                    THEN NULL
                    ELSE fwd_owner.deleted_at
               END AS deleted_at,
               CASE WHEN fwd_owner.tumbler IS NOT NULL AND fwd_owner.deleted_at IS NULL
                    THEN 'forward'
                    WHEN rc.tumbler IS NOT NULL
                    THEN 'reverse'
                    WHEN fwd_owner.tumbler IS NOT NULL
                    THEN 'forward'
                    ELSE NULL
               END AS path
    ) owner
    LEFT JOIN LATERAL (
           SELECT
               count(*) AS total_count,
               count(*) FILTER (WHERE m.collection = c.collection) AS own_count
           FROM nexus.catalog_document_chunks m
           WHERE m.tenant_id = c.tenant_id
             AND m.doc_id = owner.tumbler
    ) manifest_counts ON owner.tumbler IS NOT NULL
    WHERE c.tenant_id = ?
      AND c.collection = ?
),
scope AS (
    SELECT count(*) AS scope_chunk_total FROM base
),
candidates AS (
    SELECT chash, bucket, owner_tumbler, owner_path FROM base WHERE is_manifest_less
),
all_buckets AS (
    SELECT unnest(ARRAY['superseded', 'legacy-unmanifested', 'dead-owner',
                         'no-owner', 'unclassified']) AS bucket
),
bucket_totals AS (
    SELECT ab.bucket, COALESCE(t.bucket_total, 0) AS bucket_total
    FROM all_buckets ab
    LEFT JOIN (SELECT bucket, count(*) AS bucket_total FROM candidates GROUP BY bucket) t
           ON t.bucket = ab.bucket
),
page AS (
    SELECT chash, bucket, owner_tumbler, owner_path
    FROM candidates ORDER BY chash LIMIT ? OFFSET ?
)
SELECT 'item' AS row_kind, p.chash AS chash, p.bucket AS bucket,
       NULL::bigint AS bucket_total, NULL::bigint AS scope_chunk_total,
       p.owner_tumbler AS owner_tumbler, p.owner_path AS owner_path
FROM page p
UNION ALL
SELECT 'total' AS row_kind, NULL::text AS chash, bt.bucket AS bucket,
       bt.bucket_total, NULL::bigint AS scope_chunk_total,
       NULL::text AS owner_tumbler, NULL::text AS owner_path
FROM bucket_totals bt
UNION ALL
SELECT 'scope' AS row_kind, NULL::text AS chash, NULL::text AS bucket,
       NULL::bigint AS bucket_total, s.scope_chunk_total AS scope_chunk_total,
       NULL::text AS owner_tumbler, NULL::text AS owner_path
FROM scope s
""";

    /**
     * {@link #MANIFEST_LESS_CENSUS_SQL} with its four collection predicates read on the id columns, for the engine once gate 3
     * holds (RDR-229 P3.5c): the live notes' {@code physical_collection}, the chunk's own manifest row, the own-collection count
     * and the chunk scope. Derived from the published text, which stays byte-identical to the operator's copy; the pin
     * {@code Rdr229P35cManifestLessCensusByIdSqlTest} fails if a predicate is not rewritten or the text gains one it does not know.
     */
    static final String MANIFEST_LESS_CENSUS_BY_ID_SQL = MANIFEST_LESS_CENSUS_SQL
        .replace("d2.physical_collection = ?", "d2.physical_collection_id = ?")
        .replace("own_manifest.collection = c.collection", "own_manifest.collection_id = c.collection_id")
        .replace("m.collection = c.collection", "m.collection_id = c.collection_id")
        .replace("c.collection = ?", "c.collection_id = ?");

    /** The five census buckets, in a stable order — every response carries all five keys. */
    private static final List<String> MANIFEST_LESS_CENSUS_BUCKETS = List.of(
        "superseded", "legacy-unmanifested", "dead-owner", "no-owner", "unclassified");

    /**
     * One page of {@link #MANIFEST_LESS_CENSUS_SQL}'s classification (round 1
     * fix, critic + code-review Significant): {@code returned} and {@code
     * chashes} are THIS PAGE only (loop while {@code returned} equals the
     * requested {@code limit}); {@code totals} and {@code scopeChunkTotal} are
     * collection-WIDE, computed before LIMIT/OFFSET, and identical no matter
     * which page requested them — the field split exists precisely so a caller
     * cannot mistake a page-scoped zero for a whole-collection zero. {@code
     * totals} always carries all five bucket keys; {@code scopeChunkTotal} is
     * every chunk this tenant+collection holds, any manifest state (a wrong
     * tenant/collection or an unset RLS GUC now reads 0 here too, not just in
     * the buckets, since both would otherwise look identical to a genuinely
     * clean census).
     *
     * <p>{@code owners} (round 4, critique Significant 3) maps each chash on THIS
     * PAGE to the owner its bucket was computed from: {@code owner_tumbler} and
     * {@code owner_path} ({@code "forward"}, {@code "reverse"}, or null for
     * no-owner). A reverse-owned chash names the reverse tie-break winner, so an
     * operator can see which document a tie resolved to.
     */
    public record ManifestLessCensusResult(
        int returned,
        Map<String, List<String>> chashes,
        Map<String, Map<String, String>> owners,
        Map<String, Long> totals,
        long scopeChunkTotal) {}

    /**
     * Runs {@link #MANIFEST_LESS_CENSUS_SQL} for one page of {@code collection}'s
     * manifest-less chunks, ordered by chash ascending. {@code limit}/{@code
     * offset} behave like {@link #list}. Callers refuse a {@code quarantine-*}
     * collection before reaching here — see {@code
     * VectorHandler#requireNotQuarantineCollection} — this method does not itself
     * check the collection name.
     */
    // SANCTIONED RAW (nexus-wbfpw.4, same precedent as ChashRepository#lookup):
    // MANIFEST_LESS_CENSUS_SQL is the PUBLISHED, byte-identical-to-
    // scripts/sql/manifest_less_census.sql statement (ManifestLessCensusSqlIdentityTest
    // pins the two texts equal) — a jOOQ DSL rendering would decouple the executed
    // query from the hand-runnable psql copy Sam's ruling requires.
    public ManifestLessCensusResult manifestLessCensus(
            String tenant, String collection, int limit, int offset) {
        return manifestLessCensusBounded(tenant, collection, limit, offset, null);
    }

    /**
     * {@link #manifestLessCensus(String, String, int, int)} bounded by {@code statementTimeout} (null: no bound, the
     * route's own behaviour). This is the method that runs the sanctioned statement; the four-argument form
     * delegates here with no bound. The reaper's per-pass census runs on the shared scheduler thread, so it must not run
     * unbounded: the statement is a per-chunk LATERAL join whose cost grows with the manifest size of each chunk's
     * owner, and one document owning 79,900 of 80,000 chunks read 112 to 152 seconds under the application role
     * (T2 nexus/reaper-2x9xa-round2). The bound is its OWN statement before the census, so it is real. A census
     * cancelled by it throws with SQLSTATE 57014; the caller must treat that as "not read", never as clean.
     */
    public ManifestLessCensusResult manifestLessCensusBounded(
            String tenant, String collection, int limit, int offset, java.time.Duration statementTimeout) {
        // Six positional binds, in the SQL text's own left-to-right order (see the
        // SQL header's "substituting each positional placeholder" list): tenant and
        // collection for live_notes' scope, then tenant and collection again for
        // base's own scope, then limit/offset (round 3, the live_notes/rev_candidates
        // rewrite adds the second tenant+collection pair).
        Result<Record> rows = tenantScope.withTenant(tenant, ctx -> {
            if (statementTimeout != null) {
                PgSession.setStatementAndLockBounds(ctx, (int) Math.min(statementTimeout.toMillis(), Integer.MAX_VALUE),
                    2_000);
            }
            // RDR-229 P3.5c, item 6: from gate 3 the same statement with its four collection predicates on the id columns
            // (derived from the published text at class load, see MANIFEST_LESS_CENSUS_BY_ID_SQL); the collection's registry id
            // replaces the name in the two binds. A label with no id binds NULL, which selects no row: no collection.
            // P4.0 stage B: id-only, the name statement is no longer run (it stays published as the operator-facing text).
            Long id = IdOnly.selector(ctx, tenant, collection).idOf(collection);
            return ctx.resultQuery(MANIFEST_LESS_CENSUS_BY_ID_SQL, tenant, id, tenant, id, limit, offset).fetch();
        });

        Map<String, List<String>> chashes = new LinkedHashMap<>();
        Map<String, Map<String, String>> owners = new LinkedHashMap<>();
        Map<String, Long> totals = new LinkedHashMap<>();
        for (String bucket : MANIFEST_LESS_CENSUS_BUCKETS) {
            chashes.put(bucket, new ArrayList<>());
            totals.put(bucket, 0L);
        }
        int returned = 0;
        long scopeChunkTotal = 0L;
        for (var rec : rows) {
            String rowKind = rec.get("row_kind", String.class);
            switch (rowKind) {
                case "item" -> {
                    String chash = rec.get("chash", String.class);
                    String bucket = rec.get("bucket", String.class);
                    chashes.computeIfAbsent(bucket, b -> new ArrayList<>()).add(chash);
                    // LinkedHashMap, not Map.of: both values are null for a no-owner chash.
                    Map<String, String> owner = new LinkedHashMap<>();
                    owner.put("owner_tumbler", rec.get("owner_tumbler", String.class));
                    owner.put("owner_path", rec.get("owner_path", String.class));
                    owners.put(chash, owner);
                    returned++;
                }
                case "total" -> {
                    String bucket = rec.get("bucket", String.class);
                    Long bucketTotal = rec.get("bucket_total", Long.class);
                    totals.put(bucket, bucketTotal != null ? bucketTotal : 0L);
                }
                case "scope" -> {
                    Long total = rec.get("scope_chunk_total", Long.class);
                    scopeChunkTotal = total != null ? total : 0L;
                }
                default -> throw new IllegalStateException(
                        "manifestLessCensus: unexpected row_kind " + rowKind);
            }
        }
        return new ManifestLessCensusResult(returned, chashes, owners, totals, scopeChunkTotal);
    }

    /** One chunk {@code reapable(c)} selects (RDR-192 Step 8, bead nexus-wbfpw.17). {@code ownerlessSince}
     *  is the instant the predicate's grace counts from, {@code GREATEST(last_written_at, orphaned_at)}
     *  (the later of the last write and the moment the chunk last lost an owner,
     *  {@code nexus.chunk_orphaned_at}); for display only, the predicate decides what is listed.
     *  {@code title}, {@code catalogDocId} and {@code sourcePath} are the chunk's MANIFEST owner's catalog title, tumbler
     *  and file path (the reaper's audit samples), null when no manifest row names an owner; {@code textPrefix} is
     *  {@code left(chunk_text, 80)}. Never the chunk row's own metadata (RDR-236 Phase 3, {@link ChunkOwnerLabel}).
     *  {@code ownerlessSince} and {@code sourcePath} are both Strings: the select in
     *  {@link #reapableChunks} feeds this record by position, so keep the two in step
     *  ({@code VectorHandlerReapableRouteTest#everyReapableChunkFieldHoldsItsOwnColumn} pins it). */
    public record ReapableChunk(String chash, String createdAt, String lastWrittenAt, String ownerlessSince,
                                String title, String catalogDocId, String sourcePath, String textPrefix) {}

    /**
     * Read-only listing of the chunks {@code nexus.chunk_is_reapable} (vectors-021) selects in
     * {@code collection}, ordered by chash ascending. Selection is that function and nothing else:
     * the call shape is the one every consumer uses (RDR-192 Step 7), so with {@code graceSeconds}
     * {@code null} a chunk is listed exactly when {@code gc_quarantine_orphans} (which passes NULL)
     * would move it, at the same instant. A smaller {@code graceSeconds} lists more than any
     * destructive consumer would take: it is an advisory preview and is not clamped, because this
     * method never deletes.
     *
     * <p>{@code graceSeconds} {@code null} means the function's own default (30 days, owned by the
     * function and by nothing in Java, so it cannot drift); a value is passed as an interval in exact
     * seconds. Any collection prefix is listed; a {@code quarantine-*} collection is refused before
     * this is called (see {@code VectorHandler#requireNotQuarantineCollection}) and the predicate
     * itself excludes a quarantine sibling by {@code lifecycle_state}.
     *
     * <p>Paging: {@code afterChash} (a 64-hex chash, exclusive) is a keyset cursor and the way to
     * walk a set a consumer is shrinking as it goes; {@code offset} skips rows after the cursor and
     * is only safe for a set that does not change between pages. {@code afterChash} {@code null}
     * starts at the beginning.
     *
     * <p>A snapshot, not a reservation: the listing takes no sweep gate and no lock, so a chunk may
     * be refreshed or owned the moment after it is listed. A destructive consumer must take the gate
     * and re-check the predicate in its own statement (as {@code gc_quarantine_orphans} does), never
     * delete by the ids this returns.
     */
    public List<ReapableChunk> reapableChunks(String tenant, String collection, Long graceSeconds,
                                              String afterChash, int limit, int offset) {
        Field<org.jooq.types.YearToSecond> grace = DSL.val(
            graceSeconds == null ? null : exactSeconds(graceSeconds), SQLDataType.INTERVAL);
        // RDR-236 Phase 3: nothing here reads the chunk row's metadata. The row's title, source_path, catalog_doc_id
        // and doc_id are last-writer-wins on a shared chunk and the Phase 4 sweep removes them; the label is the
        // first 80 characters of the text plus the document the MANIFEST names as the owner (null when none does).
        // RDR-229 P3.5c: gate 3 read once; from it the owner ranks the chunk's own collection by id, the orphaning record is found
        // by id, the collection is selected by id, and chunk_is_reapable gets the request's label (a constant) for the name it
        // resolves, in place of the chunk row's own name, which a one-row rename leaves stale.
        final boolean byId = gate3.holds();
        org.jooq.Table<?> owner = ChunkOwnerLabel.ownerLateral(gate3);
        // The instant the grace counts from: the later of the last write and the orphaning record. A
        // scalar subquery on the primary key, tenant-scoped explicitly as well as by RLS; GREATEST
        // skips a NULL, so a chunk with no record reads its last_written_at. Display only: the
        // predicate below stays the one thing that decides what is listed.
        Field<java.time.OffsetDateTime> ownerlessSince = DSL.greatest(CHUNKS.LAST_WRITTEN_AT,
            DSL.field(DSL.select(CHUNK_ORPHANED_AT.ORPHANED_AT).from(CHUNK_ORPHANED_AT)
                .where(CHUNK_ORPHANED_AT.TENANT_ID.eq(CHUNKS.TENANT_ID))
                .and(CHUNK_ORPHANED_AT.COLLECTION_ID.eq(CHUNKS.COLLECTION_ID))
                .and(CHUNK_ORPHANED_AT.CHASH.eq(CHUNKS.CHASH))));
        org.jooq.Condition after = afterChash == null
            ? DSL.noCondition() : CHUNKS.CHASH.gt(dev.nexus.service.db.Chash.fromHex(afterChash).toBytes());
        return tenantScope.withTenant(tenant, ctx ->
            ctx.select(ChashHex.hex(CHUNKS.CHASH), CHUNKS.CREATED_AT, CHUNKS.LAST_WRITTEN_AT,
                       ChunkOwnerLabel.title(), ChunkOwnerLabel.docId(), ownerlessSince, ChunkOwnerLabel.filePath(),
                       ChunkOwnerLabel.textPrefix())
               .from(CHUNKS)
               .leftJoin(owner).on(DSL.trueCondition())
               .where(CHUNKS.TENANT_ID.eq(tenant)
                   .and(IdOnly.collectionIs(tenant, CHUNKS.COLLECTION_ID, collection)))
               .and(after)
               // RDR-229 P3.5b (the 5x80k EXPLAIN): tenant and collection as the call's constants, not the row's columns (equal
               // under the where above), so the inlined function's registry read runs once per statement, not once per chunk
               .and(DSL.exists(DSL.selectFrom(CHUNK_IS_REAPABLE.call(
                   DSL.val(tenant), DSL.val(collection), CHUNKS.CHASH, CHUNKS.LAST_WRITTEN_AT, grace))))
               .orderBy(CHUNKS.CHASH)
               .limit(limit).offset(offset)
               .fetch(r -> new ReapableChunk(
                   r.value1(), r.value2().toInstant().toString(), r.value3().toInstant().toString(),
                   r.value6().toInstant().toString(),
                   blankToNull(r.value4()), blankToNull(r.value5()), blankToNull(r.value7()),
                   blankToNull(r.value8()))));
    }

    /**
     * {@code seconds} as an interval whose whole magnitude sits in the day-to-second fields. Not
     * {@code YearToSecond.valueOf(Duration)}: that normalises into months and years with a fixed
     * 30-day month (CatalogRepository#olderThanInterval, nexus-ff85q).
     */
    private static org.jooq.types.YearToSecond exactSeconds(long seconds) {
        return new org.jooq.types.YearToSecond(
            new org.jooq.types.YearToMonth(0, 0),
            org.jooq.types.DayToSecond.valueOf(java.time.Duration.ofSeconds(seconds)));
    }

    private static String blankToNull(String s) {
        return s == null || s.isEmpty() ? null : s;
    }

    /**
     * Delete chunks by ID, ANTI-JOIN SCOPED against the catalog manifest
     * (RDR-191 F10c fix, bead nexus-o8dil.5).
     *
     * <p><strong>F10c — this used to be a live silent data-loss bug.</strong> By
     * RDR-108 design, identical chunk text in a collection collapses to ONE row
     * shared by every document that contains it. The pre-fix implementation
     * deleted the caller's {@code ids} set unconditionally — so "delete document
     * A's chunks" (A's own manifest chash set) silently destroyed a chunk that
     * document B's manifest still referenced, with no error and no signal. The
     * failure surfaced later and elsewhere, as {@link #fetchDocumentChunks}'s
     * {@link IllegalStateException} on B's now-dangling manifest row.
     *
     * <p>Fix: an id is deleted only when NO LIVE {@code catalog_document_chunks}
     * row in this {@code (tenant, collection)} still references it — the same
     * anti-join idiom {@code nexus.gc_quarantine_orphans} uses (catalog-023/024).
     * This is unconditional, not opt-out: every one of the nine Python callers
     * that funnel through this method either (a) already computes its own
     * "safe to delete" set from a manifest read before calling in (the
     * superseded-vectors sweeps, {@code nx t3 gc}), in which case the anti-join
     * is a no-cost second line of defense and closes a residual snapshot-to-
     * execution TOCTOU those callers' own comments flag as accepted risk, or
     * (b) targets a chash that carries no live manifest reference by
     * construction (the quarantine collection siblings, TTL-expired
     * manifest-less notes), in which case the anti-join is a no-op. The one
     * caller that WAS a live producer of dangling manifests
     * ({@code indexer._prune_misclassified_in_collection}, F8c) now safely
     * REFUSES to delete a chunk whose manifest row has not yet been rewritten
     * to the new collection, rather than silently orphaning it.
     *
     * <p><strong>"Live" INCLUDES tombstoned owners (RDR-191 GATE-2, nexus-mmkqe
     * — this REVERSES the nexus-o8dil.5 round-2 decision recorded below, kept
     * for provenance).</strong> A manifest row whose OWNING document ({@code
     * catalog_documents} via {@code doc_id = tumbler}) is soft-deleted ({@code
     * deleted_at IS NOT NULL}) STILL counts as "still referenced" and protects
     * its chunk. This is the definition-of-record three-way partition (T2
     * nexus/rdr-191-dangling-definition-of-record [22364], synthesizing Hal's
     * 2026-08-12 ruling): class (a) owner LIVE with no backing chunk is real
     * dangling; class (b) owner TOMBSTONED is the soft-tombstone contract
     * WORKING AS DESIGNED — {@code delete_document}/{@code deleteDocument}
     * deliberately leaves {@code catalog_document_chunks} rows in place so a
     * manual restore stays possible ({@code src/nexus/catalog/store_hook.py}
     * :738-741), and those rows must go on protecting their chunk until {@code
     * purge_trash}'s cascade reaps BOTH together (bounded by the grace
     * window — see {@code nexus.purge_trash}, catalog-003-soft-delete.xml,
     * fixed by nexus-5da44 to apply that same grace-window scoping to its own
     * chunk sweep). Dropping the tombstoned-owner join here is what makes this
     * method agree with that contract instead of racing it: without it, a
     * chunk this method leaves behind mid-grace-window could be swept by a
     * SEPARATE caller (a stale-manifest GC pass, a superseded-vectors sweep)
     * while the tombstoned document's manifest row still names it — producing
     * exactly the class-b-row-then-orphaned-early defect nexus-mmkqe reported
     * as live on this, the single most-travelled chunk-delete site.
     *
     * <p>THE PRIOR RULING'S OWN CONCERN WAS REAL, NOT HYPOTHETICAL — CORRECTED
     * 2026-08-12 (nexus-rnqbw, critic finding on this very fix, verified
     * empirically via {@code tests/test_o8dil5_expire_manifest_reap.py} going
     * red under the working tree). An earlier revision of this paragraph
     * claimed no production caller performs the retract-manifest-then-
     * delete-chunk ordering in one call — false. THREE Python callers do
     * exactly that, all funneling through {@code nexus.catalog.store_hook}'s
     * {@code reap_catalog_manifest_for_chashes} / {@code
     * store_delete_catalog_cleanup}: {@code nx store delete --id}, MCP
     * {@code store_delete}, and {@code HttpVectorClient.expire()}. Each
     * tombstones the owning document via {@code delete_document} and then
     * deletes the T3 chunk in the SAME call — the exact ordering the
     * round-2 decision below was built around, and the exact ordering this
     * fix's tombstone-inclusive join reopened as a leak (a false
     * anti-join-protected refusal on an ordinary single-owner delete). THE
     * FIX IS NOT a weaker anti-join here — that would reopen the
     * independent-deleter hole this method's join exists to close — it is
     * an EXPLICIT manifest-row retraction one layer up, in Python:
     * {@code store_hook.py}'s {@code _retract_manifest_rows_for_chash}
     * removes the reaped chash's own manifest row(s) BEFORE tombstoning, so
     * by the time this method's join runs there is nothing left for it to
     * (correctly) protect for that one chash, while every OTHER document's
     * manifest row referencing the same chash (RDR-108 collapse-by-design)
     * stays fully protected. See that function's own "RETRACTION, NOT JUST
     * TOMBSTONE" docstring section for the full mechanism. This method's
     * join is UNCONDITIONAL class-b protection (tier 1, below); the Python
     * retraction step is what lets an OWNER's own same-call delete coexist
     * with it, by construction rather than by narrowing this join.
     *
     * <p>PRIOR RULING (nexus-o8dil.5 round 2, SUPERSEDED above — kept so the
     * history of this decision is legible, not silently erased): "Live"
     * excludes tombstoned owners; this mirrors this same file's {@code
     * liveChunksCondition}/{@code liveChunksPredicate} idiom (~line 2903) and
     * {@code CatalogRepository#strandedChunkCount}, both of which STILL treat
     * a tombstoned-only manifest reference as dead for THEIR OWN purposes
     * (live_chunks visibility / stranded-count reporting — read-only views,
     * not a delete-path protection decision, so they are NOT reversed by this
     * fix and remain deliberately divergent from this method's join).
     *
     * <p><strong>TWO-TIER PROTECTION ACROSS THE RDR-191 DELETE-PATH QUARTET
     * — name both, do not "reconcile" them toward each other.</strong> This
     * fix, {@code gc_expire_quarantine}'s manifest guard (nexus-wnpet), and
     * {@code purge_trash}'s chunk sweep (nexus-5da44) sit in TWO DELIBERATELY
     * DIFFERENT tiers, both correct for their own surface:
     * <ul>
     *   <li><b>Tier 1 — UNCONDITIONAL class-b protection</b> (this method;
     *       {@code nexus.gc_expire_quarantine}'s manifest-reference refusal,
     *       not overridable by {@code force}). Surfaces where the actor is a
     *       GENERIC anti-join or a GC-lifecycle boundary with no notion of
     *       "this document's own grace window" in scope — a tombstoned
     *       owner's manifest row protects its chunk with no time limit
     *       attached to the protection itself. Bounded only indirectly, by
     *       {@code purge_trash} eventually reaping the tombstone.</li>
     *   <li><b>Tier 2 — GRACE-WINDOW-SCOPED protection</b> ({@code
     *       purge_trash}'s chunk sweep; {@code CatalogRepository#
     *       strandedChunkCount}'s reporting pair, nexus-erwvd). Surfaces
     *       where the actor IS the grace-window mechanism itself — a
     *       tombstoned owner protects its chunk ONLY while still inside
     *       {@code older_than}; past it, chunk/document/manifest are reaped
     *       together in one call. This is time-bounded protection BY
     *       DESIGN, because bounding it is the entire point of the surface.</li>
     * </ul>
     * A tombstoned-but-past-window owner is therefore Tier-1-protected
     * (this method still won't delete its chunk out from under a
     * still-live manifest row on some OTHER document) but NOT Tier-2-
     * protected (its OWN purge_trash sweep proceeds). That is not a
     * contradiction to fix by narrowing Tier 1 to match Tier 2's window,
     * or widening Tier 2 to match Tier 1's unconditional stance — each
     * tier answers a different question ("does ANY other reference exist"
     * vs. "has THIS document's own grace period elapsed") and collapsing
     * them would either reopen a Tier-1 hole (an independent deleter
     * racing a fresh tombstone) or break Tier 2's whole purpose (a grace
     * window that never actually reaps anything).
     *
     * <p><strong>What this trade still costs — do not soften this.</strong>
     * A chunk protected here by an already-dangling class-b/(a) manifest row
     * is NOT reclaimed by routine GC. {@code nx t3 gc} treats ANY manifest
     * reference as "keep", dangling or not, so retention stays until either
     * {@code purge_trash} ages the tombstone past its grace window (class b)
     * or RDR-191 Phase 5 reconciles a genuinely class-(a) dangling row — work
     * that has not started. The over-retention for an unreconciled class-(a)
     * row is therefore UNBOUNDED IN TIME, not "until the next GC pass"; a
     * class-(b) row is bounded by the grace window by construction. It is
     * still the right trade — the data loss the anti-join replaces was silent
     * and irreversible, this is visible and repairable — but it is a
     * deferral, not a self-healing one.
     *
     * <p>No caller in the census intends to delete a chunk a live manifest row
     * still names, so there is no wholesale-purge caller this scoping defeats.
     * Note the census itself is not trustworthy as a count: the RDR's F8b says
     * NINE callers and the audit for this fix found a tenth
     * ({@code pipeline_stages._force_t3_orphan_cleanup}).
     *
     * <p><strong>Manifest obligation (application-enforced FK, T2
     * nexus_rdr/155-manifest-fk-decision):</strong> callers remain responsible for
     * removing or updating their OWN {@code catalog_document_chunks} rows for the
     * document being deleted — this method protects chunks OTHER documents still
     * reference, it does not remove the caller's own manifest rows for them.
     *
     * @return number of rows actually deleted (RLS makes other tenants' rows invisible;
     *         a still-referenced id is silently skipped rather than counted, so this can
     *         be less than {@code ids.size()} even with no cross-tenant ids present)
     */
    public int delete(String tenant, String collection, List<String> ids) {
        // nexus-wbfpw.71: store-delete would remove quarantined rows with no audit row, and a quarantined
        // chunk has no manifest row to make the guard below protect it. Refused; the sanctioned paths are
        // restore, expiry, and the audited collection delete.
        // RDR-229 P2.5: the collection's row decides (registry cache, else one short read); a name with no row is
        // judged by its prefix. dimForCollection below then fills the cache for the rows it admits.
        dev.nexus.service.db.QuarantineOrigin.requireNotQuarantine(tenantScope, tenant, "store-delete", collection);
        int dim = dimForCollection(tenant, collection);
        if (ids == null || ids.isEmpty()) {
            CollectionRegistry.readRowForEmptyWrite(tenantScope, tenant, collection);   // a by-id call reads its row whatever its batch size
            return 0;
        }
        DimTables.ChunkTable ch = DimTables.CHUNKS.get(dim);
        final boolean byId = gate3.holds();   // RDR-229 P3.5c: read once; from gate 3 the manifest guard and the delete select by id
        return tenantScope.withTenant(tenant, ctx -> {
            // RDR-229 P3.5a: the id or the label's row FOR KEY SHARE, before any chunk row; the rows are the row's CURRENT label's
            final String coll = CollectionRegistry.requireForWrite(ctx, tenant, collection).label();
            // RDR-191 GATE-2 (nexus-mmkqe): NO deleted_at predicate on the join —
            // a manifest row protects its chunk whether its owning document is
            // live (class a) or tombstoned (class b, soft-tombstone contract
            // still in force). See the method javadoc "Live INCLUDES tombstoned
            // owners" for the full definition-of-record citation.
            var stillReferenced = DSL.exists(
                ctx.selectOne().from(CATALOG_DOCUMENT_CHUNKS)
                   .join(CATALOG_DOCUMENTS)
                       .on(CATALOG_DOCUMENTS.TENANT_ID.eq(CATALOG_DOCUMENT_CHUNKS.TENANT_ID)
                           .and(CATALOG_DOCUMENTS.TUMBLER.eq(CATALOG_DOCUMENT_CHUNKS.DOC_ID)))
                   .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(ch.tenantId())
                          .and(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID.eq(ch.collectionId()))
                          .and(ChashHex.hex(CATALOG_DOCUMENT_CHUNKS.CHASH).eq(ch.chash()))));
            return ctx.deleteFrom(ch.table())
               .where(IdOnly.collectionIs(tenant, ch.collectionId(), coll)   // the row's CURRENT label, not the request's (368cf7da04)
                   .and(ch.chash().in(ids)).andNot(stillReferenced))
               .execute();
        });
    }

    /**
     * Count chunks in a collection visible to {@code tenant}.
     *
     * <p><strong>DECISION (nexus-hz89h, reversing an nexus-oizh7 regression):</strong> see
     * {@link #dimForCollection}'s DECISION for the general dim-scoping contract (embedding-
     * column reads guarded, everything else dim-agnostic) this reversal instantiates as its
     * canonical worked example. {@code count()} is deliberately DIM-AGNOSTIC — the collection's total row count
     * across all dims, NOT scoped to the collection's dispatched dim. An earlier
     * revision of this method added an {@code embedding_<dim> IS NOT NULL} guard by
     * analogy with {@link #getEmbeddings}; that guard was a CRITICAL regression,
     * caught by substantive-critic review before merge (T2
     * {@code nexus/critique-nexus-oizh7-dim-guard-count-cross-endpoint-break.md}
     * [22539]).
     *
     * <p>The break: {@code GET /v1/vectors/stats} ({@code collection_vector_stats},
     * grouped by dim) and the Python {@code list_collections()} that sums across dims
     * for a name stay dim-agnostic regardless of what this method does, so a
     * dim-scoped {@code count()} disagrees with them for a mixed-dim collection —
     * exactly the state this class's own D1-hazard commentary calls "a real
     * reachable state, not just a corrupted-data hypothetical" (RDR-191 mid-
     * migration). At the 100%-foreign-dim extreme (start of a re-embed, before any
     * new-dim row has landed) a dim-scoped {@code count()} returns 0 for a
     * collection that plainly exists, which breaks {@code
     * HttpVectorClient._count_or_key_error}'s documented invariant that a
     * {@code list_collections}-enumerated name can never hit its zero-count
     * KeyError branch, and in turn makes {@code nx collection reindex <name>}
     * (its existence check calls {@code collection_info()} first) refuse to find a
     * collection it exists specifically to repair.
     *
     * <p>The analogy to {@link #getEmbeddings} does not hold: that method READS the
     * embedding column, so returning a foreign-dim row there is a genuine shape bug
     * (a same-length-but-empty vector). {@code count()} reads no embedding column at
     * all — it answers "how many chunks does this collection have", the same
     * question {@code stats}/{@code list_collections} answer, and must keep
     * agreeing with them. {@link TaxonomyCentroidRepository#count} already settled
     * this exact question for centroids the same way, verbatim: "this method counts
     * centroids, not centroids-at-a-dim" — the correct precedent for THIS method,
     * not the one the reverted revision cited.
     */
    public int count(String tenant, String collection) {
        int dim = dimForCollection(tenant, collection);
        DimTables.ChunkTable ch = DimTables.CHUNKS.get(dim);
        final org.jooq.Condition scope = chunkScope(ch, tenant, collection);
        long c = tenantScope.withTenant(tenant, ctx ->
            (long) ctx.fetchCount(ch.table(), scope));
        // PG count(*) is bigint; refuse to wrap rather than silently narrow.
        if (c > Integer.MAX_VALUE) {
            throw new IllegalStateException("count overflow for collection '" + collection
                                            + "': " + c);
        }
        return (int) c;
    }

    /**
     * RDR-191 Phase 1 (bead-less, RDR §Decision item 5 / Phasing "Phase 1 —
     * Prune into SQL"): the server-side anti-join move that replaces the
     * client's get-all-metadata -&gt; diff-in-Python -&gt; copy-with-
     * embeddings -&gt; delete dance ({@code chunk_quarantine.py}'s
     * {@code quarantine_orphans}). Zero chunk rows and zero embeddings
     * cross the {@code /v1/vectors} wire — only the moved count and a
     * capped sample (id + title, for logging) come back.
     *
     * @param collection          the origin collection (dim derives from this)
     * @param quarantineCollection the sibling quarantine collection name
     * @param quarantinedAt       caller-formatted stamp (matches the existing
     *                            {@code %Y-%m-%dT%H:%M:%SZ} shape so string
     *                            comparison against a later cutoff stays
     *                            chronologically correct — see the
     *                            catalog-023 changelog header)
     * @param sampleLimit         cap on the logging sample's size
     */
    public record QuarantineOutcome(long moved, List<Map<String, Object>> sample) {}

    /**
     * One bounded quarantine batch (nexus-a6mon). {@code remaining} is what is
     * still eligible after this call COMMITTED, so the caller loops on it rather
     * than inventing a terminator from a stalling count — the lesson nexus-wsx4l's
     * unreachable {@code done()} taught the same night this was written.
     */
    public record QuarantineBoundedOutcome(long moved, List<Map<String, Object>> sample, long remaining) {}

    /**
     * nexus-a6mon: move at most {@code rowLimit} orphan chunks per call, one
     * transaction, one commit. {@link #quarantineOrphans} moves every eligible
     * row in one unbounded transaction, which on a 41,032-row collection ran 58 s
     * past the edge's ~30 s cut before committing (owner-1.1 cleanup, v0.1.121).
     * The unbounded form stays for the indexer's small incremental prune; this is
     * for draining a large collection under a deadline.
     *
     * <p>{@code rowLimit <= 0} is refused by the SQL function, not defaulted to
     * unbounded — silently removing the bound would hand back the transaction
     * this exists to prevent.
     *
     * <p>The statement bound is set HERE, as its own statement before the call
     * ({@link PgSession#setGcQuarantineBoundedBounds}), because the function
     * body's own {@code set_config('statement_timeout', ...)} cannot bound the
     * statement already running it; the body's {@code lock_timeout} works, since
     * that one is armed per lock wait. Pinned by
     * {@code GcQuarantineOrphansBoundedTest#theStatementBoundIsRealBecauseItIsSetBeforeTheCall}.
     */
    public QuarantineBoundedOutcome quarantineOrphansBounded(String tenant, String collection,
                                                              String quarantineCollection,
                                                              String quarantinedAt, int sampleLimit,
                                                              int rowLimit) {
        return quarantineOrphansBounded(tenant, collection, quarantineCollection, quarantinedAt,
                                        sampleLimit, rowLimit, dimForCollection(tenant, collection),
                                        LedgerMarker.none());
    }

    /**
     * As the default-bound form, with the {@link LedgerMarker} the keyed route passes and the collection's
     * dimension that route already resolved ({@link #dimForCollection}) before it claimed its ledger row
     * (nexus-yye8l.5): an unknown collection must fail with today's plain error and no row, and the resolution
     * must not be a second {@code withTenant} inside the claim's lease.
     */
    public QuarantineBoundedOutcome quarantineOrphansBounded(String tenant, String collection,
                                                              String quarantineCollection,
                                                              String quarantinedAt, int sampleLimit,
                                                              int rowLimit, int dim,
                                                              LedgerMarker<QuarantineBoundedOutcome> marker) {
        return quarantineOrphansBounded(tenant, collection, quarantineCollection, quarantinedAt,
                                        sampleLimit, rowLimit,
                                        PgSession.DEFAULT_GC_QUARANTINE_BOUNDED_STATEMENT_TIMEOUT_MS,
                                        PgSession.DEFAULT_GC_QUARANTINE_BOUNDED_LOCK_TIMEOUT_MS, dim, marker);
    }

    /** Explicit-bound form, for tests that need a bound shorter than the default. */
    public QuarantineBoundedOutcome quarantineOrphansBounded(String tenant, String collection,
                                                              String quarantineCollection,
                                                              String quarantinedAt, int sampleLimit,
                                                              int rowLimit, int statementTimeoutMs,
                                                              int lockTimeoutMs) {
        return quarantineOrphansBounded(tenant, collection, quarantineCollection, quarantinedAt,
                                        sampleLimit, rowLimit, statementTimeoutMs, lockTimeoutMs,
                                        dimForCollection(tenant, collection), LedgerMarker.none());
    }

    private QuarantineBoundedOutcome quarantineOrphansBounded(String tenant, String collection,
                                                               String quarantineCollection,
                                                               String quarantinedAt, int sampleLimit,
                                                               int rowLimit, int statementTimeoutMs,
                                                               int lockTimeoutMs, int dim,
                                                               LedgerMarker<QuarantineBoundedOutcome> marker) {
        return GcCollectionReads.attempt(GcCollectionReads.Gate.ORIGIN, collection, quarantineCollection, gate -> tenantScope.withTenant(tenant, ctx -> {
            PgSession.setStatementAndLockBounds(ctx, statementTimeoutMs, lockTimeoutMs);
            GcCollectionReads.beforeMove();
            // P3.5a: the gate in Java, the rows by id, then the function with their current labels (GcCollectionReads)
            var labels = GcCollectionReads.enter(ctx, tenant, GcCollectionReads.Gate.ORIGIN, gate, collection, quarantineCollection);
            var rec = ctx.selectFrom(GC_QUARANTINE_ORPHANS_BOUNDED.call(
                    dim, tenant, labels.origin(), labels.sibling(), quarantinedAt, sampleLimit, rowLimit))
               .fetchOne();
            runAfterSweepSqlHook();
            long moved = rec.get(GC_QUARANTINE_ORPHANS_BOUNDED.MOVED);
            long remaining = rec.get(GC_QUARANTINE_ORPHANS_BOUNDED.REMAINING);
            JSONB sampleJson = rec.get(GC_QUARANTINE_ORPHANS_BOUNDED.SAMPLE);
            var outcome = new QuarantineBoundedOutcome(
                moved, withholdSensitiveLabels(ctx, tenant, fromJsonList(sampleJson != null ? sampleJson.data() : null)),
                remaining);
            marker.mark(ctx, outcome);
            return outcome;
        }));
    }

    /**
     * nexus-wbfpw.52: the outcome of {@link #quarantineOrphansFloored}. {@code remaining} is null for the
     * unbounded form. {@code reapableCount} and {@code totalCount} are the counts the floor was judged on
     * (null when no floor was judged: none given, or {@code force}). When {@code refused} is true nothing
     * moved and {@code moved} is 0.
     */
    public record QuarantineFlooredOutcome(long moved, List<Map<String, Object>> sample, Long remaining,
                                           boolean refused, Long reapableCount, Long totalCount) {}

    /**
     * nexus-wbfpw.52: the quarantine move with an OPTIONAL fraction floor, judged by
     * {@code nexus.gc_quarantine_orphans_floored} in the same call as the move and under the sweep gate
     * (vectors-027). A null {@code rowLimit} is the unbounded form, a positive one the bounded form (with the
     * bounded form's own statement and lock bounds, set before the call as
     * {@link #quarantineOrphansBounded} does). A null {@code floorFraction} is no floor: the move runs exactly as
     * {@link #quarantineOrphans} / {@link #quarantineOrphansBounded} would. {@code force} skips the judgement.
     */
    public QuarantineFlooredOutcome quarantineOrphansFloored(String tenant, String collection,
                                                              String quarantineCollection, String quarantinedAt,
                                                              int sampleLimit, Integer rowLimit,
                                                              Double floorFraction, Integer floorMinChunks,
                                                              boolean force) {
        return quarantineOrphansFloored(tenant, collection, quarantineCollection, quarantinedAt, sampleLimit,
            rowLimit, floorFraction, floorMinChunks, force, null);
    }

    /**
     * nexus-alsq3: as above, with the client's retention. A non-null {@code quarantineExpiresAt}
     * ({@code yyyy-MM-ddTHH:mm:ssZ}) is written by {@code nexus.gc_quarantine_orphans_floored} (vectors-056) as the
     * metadata key {@code quarantine_expires_at} on the rows this call moved, and the engine's expiry of client-moved
     * knowledge quarantine then waits for the later of its own retention and that instant. Null writes nothing. The
     * floor may be absent (null {@code floorFraction}) and the stamp still ride the call: the wrapper takes no gate of
     * its own and judges nothing, and the move is the unbounded or bounded base function untouched.
     */
    public QuarantineFlooredOutcome quarantineOrphansFloored(String tenant, String collection,
                                                              String quarantineCollection, String quarantinedAt,
                                                              int sampleLimit, Integer rowLimit,
                                                              Double floorFraction, Integer floorMinChunks,
                                                              boolean force, String quarantineExpiresAt) {
        return quarantineOrphansFloored(tenant, collection, quarantineCollection, quarantinedAt, sampleLimit,
            rowLimit, floorFraction, floorMinChunks, force, quarantineExpiresAt,
            dimForCollection(tenant, collection), LedgerMarker.none());
    }

    /**
     * As above, with the {@link LedgerMarker} the keyed route passes and the collection's dimension it already
     * resolved before claiming its ledger row (nexus-yye8l.5); only a bounded call is keyed.
     */
    public QuarantineFlooredOutcome quarantineOrphansFloored(String tenant, String collection,
                                                              String quarantineCollection, String quarantinedAt,
                                                              int sampleLimit, Integer rowLimit,
                                                              Double floorFraction, Integer floorMinChunks,
                                                              boolean force, int dim,
                                                              LedgerMarker<QuarantineFlooredOutcome> marker) {
        return quarantineOrphansFloored(tenant, collection, quarantineCollection, quarantinedAt, sampleLimit,
            rowLimit, floorFraction, floorMinChunks, force, null, dim, marker);
    }

    /** The keyed route's form with the client's retention (nexus-alsq3); see the form above. */
    public QuarantineFlooredOutcome quarantineOrphansFloored(String tenant, String collection,
                                                              String quarantineCollection, String quarantinedAt,
                                                              int sampleLimit, Integer rowLimit,
                                                              Double floorFraction, Integer floorMinChunks,
                                                              boolean force, String quarantineExpiresAt, int dim,
                                                              LedgerMarker<QuarantineFlooredOutcome> marker) {
        return GcCollectionReads.attempt(GcCollectionReads.Gate.ORIGIN, collection, quarantineCollection, gate -> tenantScope.withTenant(tenant, ctx -> {
            if (rowLimit != null) {
                PgSession.setStatementAndLockBounds(ctx,
                    PgSession.DEFAULT_GC_QUARANTINE_BOUNDED_STATEMENT_TIMEOUT_MS,
                    PgSession.DEFAULT_GC_QUARANTINE_BOUNDED_LOCK_TIMEOUT_MS);
            }
            GcCollectionReads.beforeMove();
            var labels = GcCollectionReads.enter(ctx, tenant, GcCollectionReads.Gate.ORIGIN, gate, collection, quarantineCollection);
            var rec = ctx.selectFrom(GC_QUARANTINE_ORPHANS_FLOORED.call(
                    dim, tenant, labels.origin(), labels.sibling(), quarantinedAt, sampleLimit, rowLimit,
                    floorFraction, floorMinChunks, force, quarantineExpiresAt))
               .fetchOne();
            runAfterSweepSqlHook();
            JSONB sampleJson = rec.get(GC_QUARANTINE_ORPHANS_FLOORED.SAMPLE);
            Long moved = rec.get(GC_QUARANTINE_ORPHANS_FLOORED.MOVED);
            var outcome = new QuarantineFlooredOutcome(
                moved == null ? 0L : moved,
                withholdSensitiveLabels(ctx, tenant, fromJsonList(sampleJson != null ? sampleJson.data() : null)),
                rec.get(GC_QUARANTINE_ORPHANS_FLOORED.REMAINING),
                Boolean.TRUE.equals(rec.get(GC_QUARANTINE_ORPHANS_FLOORED.REFUSED)),
                rec.get(GC_QUARANTINE_ORPHANS_FLOORED.REAPABLE_COUNT),
                rec.get(GC_QUARANTINE_ORPHANS_FLOORED.TOTAL_COUNT));
            marker.mark(ctx, outcome);
            return outcome;
        }));
    }

    public QuarantineOutcome quarantineOrphans(String tenant, String collection,
                                                String quarantineCollection,
                                                String quarantinedAt, int sampleLimit) {
        int dim = dimForCollection(tenant, collection);
        // nexus-syfes: the quarantine sibling's catalog_collections registration
        // (needed to satisfy chunks_<dim>.collection's FK) now happens INSIDE
        // nexus.gc_quarantine_orphans itself, guarded on there being an orphan
        // to move — see catalog-024-quarantine-collection-registration.xml.
        // A separate, unconditionally-committed Java-side registration here
        // (the pre-fix shape) left a permanently-orphaned projection row behind
        // for every zero-orphan pass; do not reintroduce it.
        return GcCollectionReads.attempt(GcCollectionReads.Gate.ORIGIN, collection, quarantineCollection, gate -> tenantScope.withTenant(tenant, ctx -> {
            GcCollectionReads.beforeMove();
            var labels = GcCollectionReads.enter(ctx, tenant, GcCollectionReads.Gate.ORIGIN, gate, collection, quarantineCollection);
            var rec = ctx.selectFrom(GC_QUARANTINE_ORPHANS.call(
                    dim, tenant, labels.origin(), labels.sibling(), quarantinedAt, sampleLimit))
               .fetchOne();
            long moved = rec.get(GC_QUARANTINE_ORPHANS.MOVED);
            JSONB sampleJson = rec.get(GC_QUARANTINE_ORPHANS.SAMPLE);
            return new QuarantineOutcome(moved,
                withholdSensitiveLabels(ctx, tenant, fromJsonList(sampleJson != null ? sampleJson.data() : null)));
        }));
    }

    /**
     * The gc quarantine sample with the label of every chunk a live sensitive document holds, in any collection, set
     * to null (nexus-rfvyy.9): {@code gc_quarantine_orphans*} (vectors-040) build the label in SQL from the same
     * cross-collection owner {@link ChunkOwnerLabel} names, so the engine withholds it here, after the call and in the
     * same transaction, as the Java label does in its own statement. A withheld row keeps its chash and every other
     * key is null, so a label key a later changeset adds to the SQL is withheld too (fail closed).
     */
    static List<Map<String, Object>> withholdSensitiveLabels(DSLContext ctx, String tenant,
                                                            List<Map<String, Object>> sample) {
        if (sample == null || sample.isEmpty()) return sample;
        List<String> hexes = new ArrayList<>();
        for (Map<String, Object> m : sample) {
            if (m.get("chash") instanceof String c) hexes.add(c);
        }
        Set<String> hit = ChunkSensitivity.ownedSensitiveAnywhere(ctx, tenant, hexes);
        if (hit.isEmpty()) return sample;
        List<Map<String, Object>> out = new ArrayList<>(sample.size());
        for (Map<String, Object> m : sample) {
            if (m.get("chash") instanceof String c && hit.contains(c)) {
                Map<String, Object> w = new LinkedHashMap<>();
                for (String k : m.keySet()) w.put(k, k.equals("chash") ? c : null);
                out.add(w);
            } else {
                out.add(m);
            }
        }
        return out;
    }

    /**
     * RDR-191 Phase 1: restores quarantined chunks whose chash is referenced
     * again by the catalog manifest (a heal re-referenced them, or content
     * returned) — {@code chunk_quarantine.py}'s {@code restore_rereferenced},
     * server-side.
     *
     * <p>dim derives from {@code originCollection}, the same registered row
     * {@link #quarantineOrphans} and {@link #expireQuarantine} resolve from.
     * The client runs the three GC legs restore, quarantine, expire in that
     * order on EVERY {@code nx index repo} walk, for every populated
     * collection, and the first walk over a collection reaches restore before
     * anything was ever quarantined: the sibling has no row yet, and nothing
     * needs one, because the SQL function's first statement finds no chunk in
     * the sibling and returns 0 before it reads or registers anything.
     * RDR-204 Phase 2 (nexus-ft04v.16, engine-service-v0.1.110, never
     * deployed) resolved dim from {@code quarantineCollection} instead, so
     * that first walk answered 422 and the client's best-effort wrapper
     * logged {@code gc_serverside_prune_failed} and skipped GC for the
     * collection, every walk, forever (seven such lines in the v0.1.110
     * shakeout); the client-side pre-registration written to get past it
     * (nexus-ft04v.26/.28) then left an empty sibling projection row behind
     * on every zero-orphan pass, the nexus-syfes class the shakeout's Phase E
     * exists to catch. The two collections share one embedding space by
     * construction (restore only ever moves a chunk between them, and
     * hygiene-005 copies the sibling's dimension from the origin), so the
     * origin's dim is the sibling's dim. {@code gc_restore_rereferenced}
     * still self-registers a first-ever origin from the sibling's row
     * (hygiene-005-2) when it has something to restore into it; that path is
     * reachable only through a direct SQL caller, since an origin the client
     * asks to restore into is a populated, registered collection.
     */
    public long restoreRereferenced(String tenant, String quarantineCollection, String originCollection) {
        int dim = dimForCollection(tenant, originCollection);
        // nexus-syfes: same shape as quarantineOrphans above — the origin
        // collection's registration now happens INSIDE
        // nexus.gc_restore_rereferenced, guarded on there being a restore to
        // perform (see catalog-024-quarantine-collection-registration.xml).
        return GcCollectionReads.attempt(GcCollectionReads.Gate.NONE, originCollection, quarantineCollection, gate -> tenantScope.withTenant(tenant, ctx -> {
            GcCollectionReads.beforeMove();
            // P3.5a: the function takes no sweep gate (catalog-042), so the rows are read first, then it runs with their current labels
            var labels = GcCollectionReads.enter(ctx, tenant, GcCollectionReads.Gate.NONE, originCollection, originCollection, quarantineCollection);
            // RDR-229 P3.7 (linda 2026-11-23): from gate 3 a quarantined chunk with the null origin marker is not restorable by id; say so, not a zero
            RestoreOriginMarker.requireNone(ctx, gate3, tenant, List.of(labels.sibling()), RestoreOriginMarker.originLabels(originCollection, labels.origin()), null);
            return Routines.gcRestoreRereferenced(ctx.configuration(), dim, tenant, labels.sibling(), labels.origin());
        }));
    }

    /**
     * One bounded restore batch (nexus-e8h5x), mirroring {@link
     * #QuarantineBoundedOutcome} for the opposite direction. {@code remaining}
     * is what is still eligible after this call COMMITTED, so the caller
     * loops on it exactly as {@link #quarantineOrphansBounded} does.
     */
    public record RestoreBoundedOutcome(long restored, long remaining) {}

    /**
     * nexus-e8h5x: restore at most {@code rowLimit} re-referenced chunks per
     * call, one transaction, one commit — mirrors {@link #quarantineOrphansBounded}
     * for the opposite direction. {@link #restoreRereferenced} restores every
     * eligible row in one unbounded transaction, which on a large quarantine
     * collection (about 36,000 code__1-1 rows, 2026-09-16) has the same
     * edge-deadline exposure catalog-037 fixed for the quarantine direction.
     * The unbounded form stays for the indexer's small incremental restore;
     * this is for draining a large quarantine collection under a deadline.
     *
     * <p>{@code rowLimit <= 0} is refused by the SQL function, not defaulted
     * to unbounded — silently removing the bound would hand back the
     * transaction this exists to prevent.
     *
     * <p>The statement bound is set HERE, as its own statement before the
     * call ({@link PgSession#setGcRestoreBoundedBounds}), for the identical
     * reason {@link #quarantineOrphansBounded} does: the function body's own
     * {@code set_config('statement_timeout', ...)} cannot bound the
     * statement already running it.
     */
    public RestoreBoundedOutcome restoreRereferencedBounded(String tenant, String quarantineCollection,
                                                             String originCollection, int rowLimit) {
        return restoreRereferencedBounded(tenant, quarantineCollection, originCollection, rowLimit,
                                          dimForCollection(tenant, originCollection), LedgerMarker.none());
    }

    /**
     * As the default-bound form, with the {@link LedgerMarker} the keyed route passes and the origin collection's
     * dimension it already resolved before claiming its ledger row (nexus-yye8l.5).
     */
    public RestoreBoundedOutcome restoreRereferencedBounded(String tenant, String quarantineCollection,
                                                             String originCollection, int rowLimit, int dim,
                                                             LedgerMarker<RestoreBoundedOutcome> marker) {
        return restoreRereferencedBounded(tenant, quarantineCollection, originCollection, rowLimit,
                                          PgSession.DEFAULT_GC_RESTORE_BOUNDED_STATEMENT_TIMEOUT_MS,
                                          PgSession.DEFAULT_GC_RESTORE_BOUNDED_LOCK_TIMEOUT_MS, dim, marker);
    }

    /** Explicit-bound form, for tests that need a bound shorter than the default. */
    public RestoreBoundedOutcome restoreRereferencedBounded(String tenant, String quarantineCollection,
                                                             String originCollection, int rowLimit,
                                                             int statementTimeoutMs, int lockTimeoutMs) {
        return restoreRereferencedBounded(tenant, quarantineCollection, originCollection, rowLimit,
                                          statementTimeoutMs, lockTimeoutMs,
                                          dimForCollection(tenant, originCollection), LedgerMarker.none());
    }

    private RestoreBoundedOutcome restoreRereferencedBounded(String tenant, String quarantineCollection,
                                                              String originCollection, int rowLimit,
                                                              int statementTimeoutMs, int lockTimeoutMs,
                                                              int dim, LedgerMarker<RestoreBoundedOutcome> marker) {
        return GcCollectionReads.attempt(GcCollectionReads.Gate.NONE, originCollection, quarantineCollection, gate -> tenantScope.withTenant(tenant, ctx -> {
            PgSession.setStatementAndLockBounds(ctx, statementTimeoutMs, lockTimeoutMs);
            GcCollectionReads.beforeMove();
            var labels = GcCollectionReads.enter(ctx, tenant, GcCollectionReads.Gate.NONE, originCollection, originCollection, quarantineCollection);
            RestoreOriginMarker.requireNone(ctx, gate3, tenant, List.of(labels.sibling()), RestoreOriginMarker.originLabels(originCollection, labels.origin()), null);
            var rec = ctx.selectFrom(GC_RESTORE_REREFERENCED_BOUNDED.call(
                    dim, tenant, labels.sibling(), labels.origin(), rowLimit))
               .fetchOne();
            runAfterSweepSqlHook();
            long restored = rec.get(GC_RESTORE_REREFERENCED_BOUNDED.RESTORED);
            long remaining = rec.get(GC_RESTORE_REREFERENCED_BOUNDED.REMAINING);
            var outcome = new RestoreBoundedOutcome(restored, remaining);
            marker.mark(ctx, outcome);
            return outcome;
        }));
    }

    /**
     * The most chashes one {@link #quarantineRestore} call takes: {@code gc_audit}'s own chash ceiling
     * ({@code CatalogRepository.GC_AUDIT_MAX_CHASHES}), which is also the most one reaper pass moves.
     */
    public static final int MAX_QUARANTINE_RESTORE_CHASHES = 5000;

    /**
     * What {@link #quarantineRestore} reports: one {@link Row} per distinct requested chash, in request order.
     * {@code outcome} is one of {@code restored}, {@code would_restore} (dry run), {@code present} (the origin
     * already has the chash: never overwritten, any quarantine copy left for expiry), {@code dim_conflict} (as
     * present, and the origin row and the quarantine copy hold embeddings of different widths), {@code kept} (the
     * reattach plan refused the chunk as a {@code rival} (another stored chunk names the same document position) or
     * because its owner is mid index run ({@code indexing}) or failed its last run ({@code failed}): the chunk is NOT
     * moved and stays in quarantine with its keys whatever {@code reattach} says, which keeps a rival refused across
     * pages, calls and busy retries and lets a rerun after the run has ended attach the other two; nexus-l003p) or {@code missing}
     * (neither this origin's quarantine sibling nor the origin has it). For a {@code restored} row,
     * {@code noManifest} says the chunk has no own-collection manifest row AFTER the call (false when reattach
     * wrote one) and {@code reapableAfter} is the instant the reaper may take it again (restore time plus the
     * default grace) unless an owner row is repaired first; both are null for every other outcome (and
     * {@code reapableAfter} for an attached chunk).
     *
     * <p>{@code reattach} is what the reattach step judged for the chunk, whether or not it ran: {@code attach}
     * (its owning document is live in the origin and the position is free), {@code superseded} (the document is
     * live but its manifest already holds another chunk at that position, was re-indexed, or is not safe to
     * extend), {@code no_live_owner}, {@code no_position}, {@code owned} (a present chunk that already has a
     * manifest row), or null for a chunk that is missing or a {@code dim_conflict}. {@code attached} is true
     * only when this call wrote the manifest row. {@code owner} and {@code ownerTitle} name the document the
     * metadata resolved to (null when none), {@code position} the manifest position it takes, and
     * {@code chunkTitle} the chunk's own metadata title, for the operator's re-put recipe. {@code reason} says
     * why a {@code superseded} verdict was reached ({@code indexing}, {@code complete}, {@code failed}, {@code version},
     * {@code position_taken}, {@code rival}, {@code other_collection}, {@code has_rows}, {@code past_end}, or
     * {@code race} for an attach that lost a race) and is null for every other verdict, except one: an
     * {@code attach} verdict of a call with reattach off (or its dry run) reads {@code owner_link_dropped} for a chunk
     * whose owner was named by its own {@code catalog_doc_id}/{@code doc_id} on the quarantine copy. The restored row
     * holds the CHUNK keys only (vectors-053, nexus-l003p), so that link goes with the copy and a later call cannot
     * attach the chunk; {@code owner} and {@code position} name what is lost. {@code ownerRows} and
     * {@code ownerChunks} are the owner's manifest rows in the origin after the call (before it, on a dry run)
     * and its registered chunk count, so a partial attach reads as M of N; null when no owner resolved
     * ({@code ownerChunks} also when the owner registers no count).
     *
     * <p>{@code auditId} is the {@code quarantine_restore} gc_audit row, null for a dry run or a call that
     * restored and attached nothing. {@code source} is set when the chashes came from a gc_audit row
     * ({@link #quarantineRestoreFromAudit}); {@code nextAfter} when they were selected from the sibling by
     * {@code quarantined_at} ({@link #quarantineRestoreSelected}), the chash to pass as {@code afterChash} for the
     * next page, null when the selection is exhausted.
     *
     * <p>{@code quarantineCollections} is the quarantine siblings that hold chunks of the origin, in the order the
     * restore tries them (nexus-wbfpw.55): the engine finds them itself, from the origin's name and from the chunks' own
     * {@code origin_collection} tag, never from what a client derived from the catalog row. Empty when no
     * quarantine collection holds anything of this origin. {@code auditIds} is the {@code quarantine_restore} row of
     * each sibling that moved or attached something, in the same order; {@code auditId} is the first of them (the
     * one a caller that knew of a single sibling reads).
     */
    public record QuarantineRestoreOutcome(List<Row> rows, Long auditId, boolean dryRun, Source source,
                                           String nextAfter, List<Long> auditIds, List<String> quarantineCollections) {
        /** The shape a single-sibling call reports: at most one audit row, no sibling list. */
        public QuarantineRestoreOutcome(List<Row> rows, Long auditId, boolean dryRun, Source source,
                                        String nextAfter) {
            this(rows, auditId, dryRun, source, nextAfter, auditId == null ? List.of() : List.of(auditId), List.of());
        }

        public record Row(String chash, String outcome, Boolean noManifest, String reapableAfter,
                          String reattach, boolean attached, String owner, String ownerTitle, Integer position,
                          String chunkTitle, String reason, Integer ownerRows, Integer ownerChunks) {}

        /**
         * The gc_audit row a restore was sourced from. {@code chashCount} is the row's full count and
         * {@code chashesListed} how many the row actually lists; this call took the slice starting at
         * {@code offset}, and {@code nextOffset} is where the next call starts, null when this slice reached the
         * end of the list.
         */
        public record Source(long auditId, String operation, int chashCount, int chashesListed,
                             int offset, Integer nextOffset) {}

        private List<String> chashesWith(String outcome) {
            return rows.stream().filter(r -> r.outcome().equals(outcome)).map(Row::chash).toList();
        }

        public List<String> restored() { return chashesWith("restored"); }
        public List<String> wouldRestore() { return chashesWith("would_restore"); }
        public List<String> present() { return chashesWith("present"); }
        public List<String> dimConflict() { return chashesWith("dim_conflict"); }
        public List<String> missing() { return chashesWith("missing"); }
        /** The chashes the call kept in quarantine because another stored chunk names their document position. */
        public List<String> kept() { return chashesWith("kept"); }
        /** The chashes whose manifest row this call wrote. */
        public List<String> attached() { return rows.stream().filter(Row::attached).map(Row::chash).toList(); }
        /** The chashes the reattach step judged with {@code verdict} (see {@link Row}). */
        public List<String> reattachVerdict(String verdict) {
            return rows.stream().filter(r -> verdict.equals(r.reattach())).map(Row::chash).toList();
        }
    }

    /** The gc_audit operations whose chash list names chunks that were moved INTO a quarantine sibling. */
    static final Set<String> QUARANTINING_OPERATIONS =
        Set.of("reaper_quarantine", "gc_quarantine_orphans", "gc_quarantine_orphans_bounded");

    /**
     * Quarantine RESTORE (Sam's ruling 2026-10-01, RDR-192 Step 9 Day-2): moves the named chunks from the
     * origin's {@code quarantine-} sibling back to the origin, with no manifest row required, in one statement
     * under the exclusive sweep gate ({@code nexus.quarantine_restore_chunks}, vectors-025). A chash the origin
     * already has is skipped, never overwritten; a chash that is nowhere reports missing; the restored row takes
     * a fresh {@code last_written_at}, so it is not immediately reapable. {@code dryRun} classifies only: no gate,
     * no move, no audit row. The statement bound is set here, as its own statement before the call, for the
     * reason {@link #restoreRereferencedBounded} gives.
     *
     * <p><strong>The sibling.</strong> {@code quarantineCollection} null (what {@code POST /gc/quarantine-restore}
     * always passes) means the engine finds the sibling or siblings itself ({@link #resolveQuarantineSiblings}), so
     * the verb reaches a chunk wherever it was put, whatever the origin's catalog row says (nexus-wbfpw.55). A
     * non-null name restricts the call to exactly that registered quarantine collection.
     *
     * @throws IllegalArgumentException an empty or oversized list, a malformed chash, an origin that is itself a
     *         quarantine collection, or a sibling that is not a registered quarantine collection
     */
    public QuarantineRestoreOutcome quarantineRestore(String tenant, String originCollection,
                                                       String quarantineCollection, List<String> chashes,
                                                       String actor, boolean dryRun) {
        return quarantineRestore(tenant, originCollection, quarantineCollection, chashes, actor, dryRun, true);
    }

    /**
     * {@link #quarantineRestore(String, String, String, List, String, boolean)} with an explicit {@code reattach}
     * choice. With {@code reattach} (the default) a chunk whose metadata names a document that is still live in
     * the origin also gets that document's manifest row at the chunk's position, so it is visible to search and
     * get again; a position the document's manifest already holds a different chunk at reports {@code superseded}
     * and writes nothing. Without it the chunks move as bytes only, and the result still says what reattach would
     * have done. See {@code vectors-025}'s header for the full rules.
     */
    public QuarantineRestoreOutcome quarantineRestore(String tenant, String originCollection,
                                                       String quarantineCollection, List<String> chashes,
                                                       String actor, boolean dryRun, boolean reattach) {
        return quarantineRestore(tenant, originCollection, quarantineCollection, chashes, actor, dryRun, reattach,
                                 null, null, null, null);
    }

    /**
     * The keyed form of {@link #quarantineRestore} (RDR-222, nexus-k9kr9): never a dry run; every sibling runs in
     * ONE transaction that also commits the ledger marker (see {@link KeyedRestore}).
     */
    public QuarantineRestoreOutcome quarantineRestoreKeyed(String tenant, String originCollection,
                                                            List<String> chashes, String actor, boolean reattach,
                                                            KeyedRestore keyed) {
        return quarantineRestore(tenant, originCollection, null, chashes, actor, false, reattach, null, null, null,
                                 java.util.Objects.requireNonNull(keyed, "keyed"));
    }

    /**
     * {@link #quarantineRestore} for the chashes a gc_audit row lists: the slice {@code [offset, offset + limit)}
     * of the row's chash list. Page with {@code outcome.source().nextOffset()} while it is not null. The row must be
     * this tenant's (RLS hides another tenant's, which reads as no such row), name {@code originCollection}, and
     * be an operation that moved chunks into quarantine. A row that lists only a SAMPLE of what it moved
     * ({@code details.chashes_is_sample}: every {@code gc_quarantine_orphans} row, which is how {@code nx index repo}
     * and {@code nx t3 gc} quarantine) is refused, because restoring the sample would restore some of the chunks
     * and silently leave the rest; select those from the sibling by {@code quarantined_at}
     * ({@link #quarantineRestoreSelected}) instead. A {@code quarantine_restore} row lists chashes that moved the
     * other way and is refused.
     */
    public QuarantineRestoreOutcome quarantineRestoreFromAudit(String tenant, String originCollection,
                                                                String quarantineCollection, long auditId,
                                                                int offset, int limit, String actor,
                                                                boolean dryRun) {
        return quarantineRestoreFromAudit(tenant, originCollection, quarantineCollection, auditId, offset, limit,
                                          actor, dryRun, true);
    }

    /** {@link #quarantineRestoreFromAudit(String, String, String, long, int, int, String, boolean)} with an explicit reattach choice. */
    public QuarantineRestoreOutcome quarantineRestoreFromAudit(String tenant, String originCollection,
                                                                String quarantineCollection, long auditId,
                                                                int offset, int limit, String actor,
                                                                boolean dryRun, boolean reattach) {
        return quarantineRestoreFromAudit(tenant, originCollection, quarantineCollection, auditId, offset, limit,
                                          actor, dryRun, reattach, null);
    }

    /**
     * The keyed form of {@link #quarantineRestoreFromAudit} (RDR-222, nexus-k9kr9): never a dry run; every sibling
     * runs in ONE transaction that also commits the ledger marker (see {@link KeyedRestore}).
     */
    public QuarantineRestoreOutcome quarantineRestoreFromAuditKeyed(String tenant, String originCollection,
                                                                     long auditId, int offset, int limit,
                                                                     String actor, boolean reattach,
                                                                     KeyedRestore keyed) {
        return quarantineRestoreFromAudit(tenant, originCollection, null, auditId, offset, limit, actor, false,
                                          reattach, java.util.Objects.requireNonNull(keyed, "keyed"));
    }

    private QuarantineRestoreOutcome quarantineRestoreFromAudit(String tenant, String originCollection,
                                                                 String quarantineCollection, long auditId,
                                                                 int offset, int limit, String actor,
                                                                 boolean dryRun, boolean reattach,
                                                                 KeyedRestore keyed) {
        if (offset < 0 || limit <= 0) {
            throw new IllegalArgumentException("offset must be >= 0 and limit >= 1, got " + offset + "/" + limit);
        }
        var row = tenantScope.withTenant(tenant, ctx -> ctx
            .select(GC_AUDIT.OPERATION, GC_AUDIT.COLLECTION, GC_AUDIT.CHASH_COUNT, GC_AUDIT.CHASHES, GC_AUDIT.DETAILS,
                    GC_AUDIT.COLLECTION_ID)
            .from(GC_AUDIT)
            .where(GC_AUDIT.TENANT_ID.eq(tenant).and(GC_AUDIT.ID.eq(auditId)))
            .fetchOne());
        if (row == null) {
            throw new IllegalArgumentException("no gc_audit row " + auditId + " for this tenant");
        }
        String operation = row.value1();
        if (!QUARANTINING_OPERATIONS.contains(operation)) {
            throw new IllegalArgumentException("gc_audit row " + auditId + " is a " + operation
                + " row, not one that moved chunks into quarantine (expected one of "
                + new java.util.TreeSet<>(QUARANTINING_OPERATIONS) + ")");
        }
        // RDR-229 P3.5c: from gate 3 the audit row names its collection by the id it was written with (the name is history, and
        // a one-row rename leaves it stale). One narrow exception (linda R2): a row recorded before collection ids (NULL id) is
        // compared by its stored name, and the restore goes ahead only if a live collection holds that label now; nothing else acts
        // on pre-id history.
        final boolean auditById = gate3.holds();
        final Long originId = auditById
            ? IdOnly.selector(tenantScope, tenant, originCollection).idOf(originCollection) : null;
        if (auditById && row.value6() == null) {
            if (!originCollection.equals(row.value2())) {
                throw new IllegalArgumentException("gc_audit row " + auditId + " is for collection " + row.value2()
                    + ", not " + originCollection);
            }
            // a LIVE holder explicitly: the ordered idOf above falls back to the newest tombstone, which holds no label for this purpose
            final String storedLabel = row.value2();
            Long liveHolder = tenantScope.withTenant(tenant, ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID)
                .from(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant))
                .and(CATALOG_COLLECTIONS.NAME.eq(storedLabel)).and(CollectionSelector.live())
                .fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID));
            if (liveHolder == null) {
                throw new IllegalArgumentException("gc_audit row " + auditId + ": recorded before collection ids, under label "
                    + row.value2() + "; no live collection holds " + row.value2());
            }
        } else if (auditById ? !row.value6().equals(originId) : !originCollection.equals(row.value2())) {
            throw new IllegalArgumentException("gc_audit row " + auditId + " is for collection " + row.value2()
                + ", not " + originCollection);
        }
        List<String> listed;
        boolean isSample = false;
        String movedInto = null;
        try {
            listed = MAPPER.readValue(row.value4().data(), new TypeReference<List<String>>() {});
            if (row.value5() != null) {
                var details = MAPPER.readTree(row.value5().data());
                isSample = details.path("chashes_is_sample").asBoolean(false);
                movedInto = details.hasNonNull("quarantine_collection")
                    ? details.get("quarantine_collection").asText() : null;
            }
        } catch (com.fasterxml.jackson.core.JsonProcessingException e) {
            throw new IllegalStateException("gc_audit row " + auditId + " has an unreadable chash list", e);
        }
        if (isSample) {
            throw new IllegalArgumentException("gc_audit row " + auditId + " (" + operation + ") lists only a sample of "
                + "the " + row.value3() + " chashes it moved (chashes_is_sample), " + listed.size()
                + " of them, so restoring from it would leave the rest in quarantine without saying so; "
                + "select them from the quarantine collection by quarantined_at instead "
                + "(quarantined_since / quarantined_before)");
        }
        // The audit row records where THIS move actually put the chunks, so it is the sibling of an audit restore:
        // a caller that names another one (the explicit form; the route names none) is refused by name rather than
        // discovered by a wall of "missing". A row that records no sibling falls back to the engine's own lookup.
        if (movedInto != null && quarantineCollection != null && !movedInto.equals(quarantineCollection)) {
            throw new IllegalArgumentException("gc_audit row " + auditId + " moved its chunks into " + movedInto
                + ", not " + quarantineCollection + "; the quarantine collection of an audit restore is the one the "
                + "row names");
        }
        int end = Math.min(listed.size(), offset + limit);
        List<String> slice = offset >= listed.size() ? List.of() : listed.subList(offset, end);
        Integer next = end < listed.size() ? end : null;
        var source = new QuarantineRestoreOutcome.Source(auditId, operation, row.value3(), listed.size(),
                                                         offset, next);
        if (slice.isEmpty()) {
            return markedOnly(tenant, originCollection, new QuarantineRestoreOutcome(List.of(), null, dryRun, source, null), keyed);
        }
        String[] hex = canonicalChashes(slice);
        List<String> siblings = resolveRestoreSiblings(tenant, originCollection,
            quarantineCollection != null ? quarantineCollection : movedInto);
        return restoreAcross(tenant, originCollection, siblings, hex, actor, dryRun, reattach, auditId, source, null,
                             keyed);
    }

    /**
     * {@link #quarantineRestore} for the chunks that sit in the origin's quarantine sibling and were quarantined
     * from {@code originCollection} within a window: {@code quarantined_at} (the stamp the move writes into the
     * chunk's metadata) at or after {@code since} and strictly before {@code before}, either bound optional but not
     * both absent (restoring a whole sibling is something to ask for by naming a very early {@code since}, not
     * something to get by leaving a flag off). Takes at most {@code limit} chashes past {@code afterChash} in chash
     * order; page with {@code outcome.nextAfter()} while it is not null. This is the way back for a
     * {@code gc_quarantine_orphans} move, whose gc_audit row carries only a sample.
     *
     * <p>The selection is a snapshot and the restore re-checks everything, so a chunk that left the sibling between
     * the two simply reports missing.
     */
    public QuarantineRestoreOutcome quarantineRestoreSelected(String tenant, String originCollection,
                                                               String quarantineCollection,
                                                               java.time.Instant since, java.time.Instant before,
                                                               String afterChash, int limit, String actor,
                                                               boolean dryRun) {
        return quarantineRestoreSelected(tenant, originCollection, quarantineCollection, since, before, afterChash,
                                         limit, actor, dryRun, true);
    }

    /** {@link #quarantineRestoreSelected(String, String, String, java.time.Instant, java.time.Instant, String, int, String, boolean)} with an explicit reattach choice. */
    public QuarantineRestoreOutcome quarantineRestoreSelected(String tenant, String originCollection,
                                                               String quarantineCollection,
                                                               java.time.Instant since, java.time.Instant before,
                                                               String afterChash, int limit, String actor,
                                                               boolean dryRun, boolean reattach) {
        return quarantineRestoreSelected(tenant, originCollection, quarantineCollection, since, before, afterChash,
                                         limit, actor, dryRun, reattach, null);
    }

    /**
     * The keyed form of {@link #quarantineRestoreSelected} (RDR-222, nexus-k9kr9): never a dry run; every sibling
     * runs in ONE transaction that also commits the ledger marker (see {@link KeyedRestore}). The selection read
     * ahead of it is a snapshot in a transaction of its own, as in the unkeyed form.
     */
    public QuarantineRestoreOutcome quarantineRestoreSelectedKeyed(String tenant, String originCollection,
                                                                    java.time.Instant since, java.time.Instant before,
                                                                    String afterChash, int limit, String actor,
                                                                    boolean reattach, KeyedRestore keyed) {
        return quarantineRestoreSelected(tenant, originCollection, null, since, before, afterChash, limit, actor,
                                         false, reattach, java.util.Objects.requireNonNull(keyed, "keyed"));
    }

    private QuarantineRestoreOutcome quarantineRestoreSelected(String tenant, String originCollection,
                                                                String quarantineCollection,
                                                                java.time.Instant since, java.time.Instant before,
                                                                String afterChash, int limit, String actor,
                                                                boolean dryRun, boolean reattach,
                                                                KeyedRestore keyed) {
        if (since == null && before == null) {
            throw new IllegalArgumentException(
                "name a quarantined_at window: quarantined_since and/or quarantined_before");
        }
        if (since != null && before != null && !since.isBefore(before)) {
            throw new IllegalArgumentException("quarantined_since must be before quarantined_before, got "
                + since + " / " + before);
        }
        if (limit <= 0 || limit > MAX_QUARANTINE_RESTORE_CHASHES) {
            throw new IllegalArgumentException("limit must be 1 to " + MAX_QUARANTINE_RESTORE_CHASHES + ", got " + limit);
        }
        List<String> siblings = resolveRestoreSiblings(tenant, originCollection, quarantineCollection);
        String after = afterChash == null ? null
            : dev.nexus.service.db.Chash.requireCanonical(afterChash, "after_chash");

        Field<String> stampText = DSL.jsonbGetAttributeAsText(CHUNKS.METADATA, "quarantined_at");
        // A stamp that is not a timestamp (never written by the engine or the client) reads null here rather than
        // failing the cast for every row of the collection, and so is never selected.
        Field<java.time.OffsetDateTime> stamp = DSL.when(
                stampText.likeRegex("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+(Z|[+-][0-9:]+)$"),
                stampText.cast(SQLDataType.TIMESTAMPWITHTIMEZONE))
            .else_(DSL.castNull(SQLDataType.TIMESTAMPWITHTIMEZONE));
        org.jooq.Condition win = DSL.noCondition();
        if (since != null) win = win.and(stamp.ge(since.atOffset(java.time.ZoneOffset.UTC)));
        if (before != null) win = win.and(stamp.lt(before.atOffset(java.time.ZoneOffset.UTC)));
        final org.jooq.Condition window = win;
        Field<String> originStamp = DSL.jsonbGetAttributeAsText(CHUNKS.METADATA, "origin_collection");
        org.jooq.Condition fromThisOrigin = RestoreOriginMarker.windowOrigin(gate3, tenant, originCollection, originStamp);
        org.jooq.Condition past = after == null
            ? DSL.noCondition() : CHUNKS.CHASH.gt(dev.nexus.service.db.Chash.fromHex(after).toBytes());
        if (siblings.isEmpty()) {
            return markedOnly(tenant, originCollection, new QuarantineRestoreOutcome(List.of(), null, dryRun, null, null,
                                                                    List.of(), siblings), keyed);
        }
        // Distinct chashes in order: the same chunk can sit in two siblings (the reaper's and a client's), and the
        // cursor pages by chash, so a chash is selected once however many siblings hold it.
        List<String> selected = tenantScope.withTenant(tenant, ctx ->
            ctx.select(ChashHex.hex(CHUNKS.CHASH))
               .from(CHUNKS)
               .where(CHUNKS.TENANT_ID.eq(tenant)
                   .and(IdOnly.collectionIn(tenant, CHUNKS.COLLECTION_ID, siblings)))
               .and(fromThisOrigin).and(window).and(past)
               .groupBy(CHUNKS.CHASH)
               .orderBy(CHUNKS.CHASH)
               .limit(limit)
               .fetch(r -> r.value1()));
        if (selected.isEmpty()) {
            return markedOnly(tenant, originCollection, new QuarantineRestoreOutcome(List.of(), null, dryRun, null, null,
                                                                    List.of(), siblings), keyed);
        }
        String next = selected.size() == limit ? selected.get(selected.size() - 1) : null;
        // The cursor goes in with the call, so the outcome the keyed marker stores is the outcome the caller gets.
        return restoreAcross(tenant, originCollection, siblings, canonicalChashes(selected), actor, dryRun,
                             reattach, null, null, next, keyed);
    }

    /** The origin of a restore: a registered, live, non-quarantine collection, never a bare name. */
    private void checkRestoreOrigin(String tenant, String originCollection) {
        // RDR-229 P2.5: the origin's row decides (registry cache, else one short read); no row, the prefix.
        if (originCollection == null || originCollection.isBlank()
                || dev.nexus.service.db.QuarantineOrigin.isQuarantine(tenantScope, tenant, originCollection)) {
            throw new IllegalArgumentException("the origin collection must be a non-quarantine collection, got: "
                + originCollection + " (name the collection the chunks came from, not its quarantine- sibling)");
        }
        // The origin is the registered catalog row, never a name: an origin that is gone fails loud here. It must
        // be live, the only state the reaper visits; restoring into a dormant or disputed collection would put
        // chunks where nothing is looking after them.
        // nexus-mp8ys: a renamed-away origin keeps lifecycle_state 'live' and names its successor, so the
        // lifecycle test below cannot see it; restoring into it would strand the chunks under a name nothing
        // routes to. Refused 409 naming the successor, as every other implicit write to a retired name is.
        var origin = CollectionRegistry.lookupWritable(tenantScope, tenant, originCollection);
        if (!"live".equals(origin.lifecycleState())) {
            throw new IllegalArgumentException(originCollection + " is not a live collection (lifecycle_state="
                + origin.lifecycleState() + "); a restore goes into a live collection");
        }
    }

    /** A sibling a caller named: a registered quarantine collection. */
    private void checkRestoreSibling(String tenant, String quarantineCollection) {
        // RDR-229 P2.5: the sibling's row decides (registry cache, else one short read), not its name. A name with
        // no row keeps its old outcomes: a prefixed one is "not registered" below, a plain one is not a sibling.
        Optional<String> state = CollectionRegistry.lifecycleState(tenantScope, tenant, quarantineCollection);
        if (state.isPresent() && !"quarantine".equals(state.get())) {
            throw new IllegalArgumentException(quarantineCollection + " is not a quarantine collection (lifecycle_state="
                + state.get() + ")");
        }
        if (!dev.nexus.service.db.QuarantineOrigin.isQuarantine(state, quarantineCollection)) {
            throw new IllegalArgumentException("the quarantine collection must be a quarantine- sibling, got: "
                + quarantineCollection);
        }
        CollectionRegistry.lookup(tenantScope, tenant, quarantineCollection);
    }

    /**
     * The quarantine siblings a restore into {@code originCollection} looks in. {@code named} is the sibling a
     * caller (or an audit row) names, restricting the call to exactly that one; null means the engine finds them
     * itself, via {@link #resolveQuarantineSiblings}. Either way the origin is checked first, so an origin that is
     * gone or not live is refused before anything is looked up.
     */
    private List<String> resolveRestoreSiblings(String tenant, String originCollection, String named) {
        checkRestoreOrigin(tenant, originCollection);
        if (named != null) {
            checkRestoreSibling(tenant, named);
            return List.of(named);
        }
        return resolveQuarantineSiblings(tenant, originCollection);
    }

    /**
     * Where chunks of {@code originCollection} may be quarantined, found by the engine and not by what a client
     * derived (nexus-wbfpw.55, RDR-192 Phase 3 gate I-1). The reaper names its sibling from the collection's NAME
     * ({@code quarantine-<name>}); the client's {@code nx index repo} names its from the catalog ROW; catalog-044
     * rewrote {@code owner_id} on repo collections after chunks had been moved, so the two disagree in production
     * and a client-derived name reaches nothing. So a sibling here is either
     * <ul>
     *   <li>the reaper's own name for the origin ({@code quarantine-} + the origin's name), when registered, or
     *   <li>any registered quarantine collection of the tenant that holds at least one chunk whose
     *       {@code origin_collection} tag names the origin (the tag the move writes into every chunk it takes,
     *       never parsed out of the sibling's name).
     * </ul>
     * Two origins that share one sibling (what the row rule gave a slug collection and its conformant twin) both
     * find it, and each restores only its own chunks, because the restore function matches the tag too. The
     * reaper's own name comes first, the rest by name. Probed per registered quarantine collection, so the cost is
     * the quarantined rows themselves, never the tenant's whole chunk table. Empty when nothing is quarantined from
     * the origin.
     */
    public List<String> resolveQuarantineSiblings(String tenant, String originCollection) {
        return tenantScope.withTenant(tenant, ctx -> siblingNames(ctx, tenant, originCollection, gate3));
    }

    /**
     * What a {@code resolve_siblings} request learned (nexus-wbfpw.64): the quarantine siblings in the order
     * {@link #resolveQuarantineSiblings} gives them, or {@code timedOut} when the read ran into its statement bound
     * and the list is unknown (never an empty list standing in for "none": that answer would let a client conclude
     * nothing is stranded).
     */
    public record SiblingResolution(List<String> names, boolean timedOut) {
        public SiblingResolution {
            names = List.copyOf(names);
        }
    }

    /**
     * {@link #resolveQuarantineSiblings} under a statement bound of its own
     * ({@link PgSession#DEFAULT_QUARANTINE_SIBLING_RESOLUTION_STATEMENT_TIMEOUT_MS}), for the expire-quarantine and
     * restore-rereferenced routes, which run it on every request that asks (nexus-wbfpw.64). The bound is a
     * separate statement ahead of the read in its own transaction, so it bounds the read and nothing after it; a
     * bound that trips (SQLSTATE 57014) is reported as {@link SiblingResolution#timedOut()}, not thrown, because the
     * page the request also asked for must still run.
     *
     * <p>No index backs the {@code origin_collection} tag, on purpose (nexus-wbfpw.64). The read walks the primary-key
     * prefix {@code (tenant_id, collection)} of each quarantine collection and filters the tag on the heap, so its cost
     * is those collections' own rows and never the rest of the tenant's chunks. Measured through the service role under
     * FORCE RLS (a superuser connection bypasses RLS and shows an index doing far better than it can in production:
     * 0.05 to 0.1 ms, which is not what {@code nexus_svc} gets), on 100,000 non-quarantine rows beside the quarantine
     * rows, none tagged for the origin, the worst case: 3 to 16 ms over 12,800 quarantine rows in 8 siblings
     * (production measured 7.77 ms), 90 to 142 ms over 140,400 in 18. An expression index on
     * {@code (tenant_id, collection, (metadata->>'origin_collection'))}, full or partial to the rows that carry the tag,
     * took the second to 54 to 69 ms, about 1.6 times, because under RLS the tag test is a filter on the index scan and
     * not an index condition ({@code jsonb ->> text} is not leakproof; see the master changelog's note on the removed
     * {@code catalog-038}). The partial form is small (1.3 MB over the 140,400 rows) and costs the write of an untagged
     * row nothing measurable; the full form added 15 to 25 percent to a 20,000-row bulk insert. Neither was added: a gain
     * of 1.6 times on a read that runs once per collection per run does not pay for a migration that puts an index on every
     * leaf of the partitioned table, and the statement bound already covers about 2 million quarantine rows, roughly 150
     * times production's. Past about a million, add the partial index.
     */
    public SiblingResolution resolveQuarantineSiblingsBounded(String tenant, String originCollection) {
        return resolveQuarantineSiblingsBounded(tenant, originCollection,
            PgSession.DEFAULT_QUARANTINE_SIBLING_RESOLUTION_STATEMENT_TIMEOUT_MS);
    }

    /** Explicit-bound form, for tests that need a bound shorter than the default. */
    public SiblingResolution resolveQuarantineSiblingsBounded(String tenant, String originCollection,
                                                               int statementTimeoutMs) {
        try {
            List<String> names = tenantScope.withTenant(tenant, ctx -> {
                PgSession.setStatementAndLockBounds(ctx, statementTimeoutMs,
                    PgSession.DEFAULT_QUARANTINE_SIBLING_RESOLUTION_LOCK_TIMEOUT_MS);
                return siblingNames(ctx, tenant, originCollection, gate3);
            });
            return new SiblingResolution(names, false);
        } catch (RuntimeException e) {
            // 55P03 is a lock wait that ran out: a reader waiting behind an exclusive lock on the chunks table.
            // It is the same "could not read inside the bound" as 57014 and is answered the same way.
            String state = sqlState(e);
            if (QUERY_CANCELED.equals(state) || LOCK_NOT_AVAILABLE.equals(state)) {
                return new SiblingResolution(List.of(), true);
            }
            throw e;
        }
    }

    private static List<String> siblingNames(DSLContext ctx, String tenant, String originCollection, Gate3 gate3) {
        final boolean byId = gate3.holds();   // RDR-229 P3.5c: read once; from gate 3 the registry row joins its chunk rows by id
        String reaperName = dev.nexus.service.db.QuarantineOrigin.PREFIX + originCollection;
        List<String> found =
            ctx.select(CATALOG_COLLECTIONS.NAME).from(CATALOG_COLLECTIONS)
               .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)
                   .and(CATALOG_COLLECTIONS.LIFECYCLE_STATE.eq("quarantine"))
                   .and(CATALOG_COLLECTIONS.NAME.eq(reaperName).or(DSL.exists(
                       DSL.selectOne().from(CHUNKS)
                          .where(CHUNKS.TENANT_ID.eq(CATALOG_COLLECTIONS.TENANT_ID)
                              .and(CHUNKS.COLLECTION_ID.eq(CATALOG_COLLECTIONS.COLLECTION_ID))
                              // the origin by its id from the latch, the label tag before it (QuarantineOrigin's one definition)
                              .and(dev.nexus.service.db.QuarantineOrigin.taggedWith(byId, tenant, originCollection)))))))
               .fetch(CATALOG_COLLECTIONS.NAME);
        if (byId) {
            dev.nexus.service.db.QuarantineOrigin.warnOfRowsWithNoOriginId(ctx, tenant, originCollection);
        }
        var ordered = new ArrayList<String>(found.size());
        if (found.contains(reaperName)) ordered.add(reaperName);
        found.stream().filter(n -> !n.equals(reaperName)).sorted().forEach(ordered::add);
        return List.copyOf(ordered);
    }

    private static String[] canonicalChashes(List<String> chashes) {
        if (chashes == null || chashes.isEmpty()) {
            throw new IllegalArgumentException("at least one chash is required");
        }
        if (chashes.size() > MAX_QUARANTINE_RESTORE_CHASHES) {
            throw new IllegalArgumentException("at most " + MAX_QUARANTINE_RESTORE_CHASHES
                + " chashes per call, got " + chashes.size());
        }
        String[] hex = new String[chashes.size()];
        for (int i = 0; i < hex.length; i++) {
            hex[i] = dev.nexus.service.db.Chash.requireCanonical(chashes.get(i), "chashes[" + i + "]");
        }
        return hex;
    }

    private QuarantineRestoreOutcome quarantineRestore(String tenant, String originCollection,
                                                        String quarantineCollection, List<String> chashes,
                                                        String actor, boolean dryRun, boolean reattach,
                                                        Long sourceAuditId,
                                                        QuarantineRestoreOutcome.Source source, String nextAfter,
                                                        KeyedRestore keyed) {
        String[] hex = canonicalChashes(chashes);
        List<String> siblings = resolveRestoreSiblings(tenant, originCollection, quarantineCollection);
        return restoreAcross(tenant, originCollection, siblings, hex, actor, dryRun, reattach, sourceAuditId, source,
                             nextAfter, keyed);
    }

    /**
     * Runs the restore statement against each sibling in turn for the chashes still unresolved. A chash another
     * sibling had already restored, or that the origin already holds, is final and is not asked about again; one
     * that reads {@code missing} goes on to the next sibling. Each sibling that moved or attached something writes
     * its own {@code quarantine_restore} gc_audit row (the statement is per sibling, and so is the row). With no
     * sibling every chash reads missing.
     *
     * <p>Each sibling is its OWN transaction, so the call as a whole is not atomic. A lock or statement bound that
     * trips on a later sibling leaves the earlier ones committed; the {@link QuarantineRestoreBusyException} then
     * carries their audit ids and chashes, and the same call sent again finishes the rest (a chash already restored
     * reads {@code present}).
     *
     * <p>A chunk a sibling's plan refuses as {@code rival} reads {@code kept} and stays in its quarantine sibling
     * with its keys (nexus-l003p), so the other version, wherever it sits, still sees it as a rival on this call, on a
     * later page, in a separate call and on the retry of a busy one; no cross-sibling pre-pass is needed. A
     * {@code kept} row is final for the call (it is not {@code missing}, so no later sibling is asked about it).
     */
    private QuarantineRestoreOutcome restoreAcross(String tenant, String originCollection, List<String> siblings,
                                                    String[] hex, String actor, boolean dryRun, boolean reattach,
                                                    Long sourceAuditId, QuarantineRestoreOutcome.Source source,
                                                    String nextAfter, KeyedRestore keyed) {
        RestoreOriginMarker.refuseRequested(tenantScope, gate3, tenant, originCollection, siblings, hex);
        if (keyed != null) {
            return restoreAcrossKeyed(tenant, originCollection, siblings, hex, actor, reattach, sourceAuditId, source,
                                      nextAfter, keyed);
        }
        if (siblings.isEmpty()) {
            readOriginForEmptyRestore(tenant, originCollection);   // no sibling: a by-id call still reads its origin's row
            return noSiblingOutcome(hex, dryRun, source, nextAfter);
        }
        var byChash = new java.util.LinkedHashMap<String, QuarantineRestoreOutcome.Row>();
        for (String h : hex) byChash.putIfAbsent(h, missingRow(h));
        var auditIds = new ArrayList<Long>();
        List<String> pending = new ArrayList<>(byChash.keySet());
        for (String sibling : siblings) {
            if (pending.isEmpty()) break;
            org.jooq.Result<?> rows;
            try {
                rows = restoreRows(tenant, originCollection, sibling, pending.toArray(String[]::new), actor, dryRun,
                                   reattach, sourceAuditId);
            } catch (QuarantineRestoreBusyException busy) {
                // Each sibling is its own transaction, so a trip here leaves the earlier siblings committed. Say so:
                // the caller reports "nothing moved" only when that is true of the whole call.
                if (auditIds.isEmpty()) throw busy;
                throw busy.withProgress(auditIds, byChash.values().stream()
                    .filter(row -> "restored".equals(row.outcome()) || row.attached())
                    .map(QuarantineRestoreOutcome.Row::chash).toList());
            }
            Long auditId = foldSiblingRows(byChash, rows);
            if (auditId != null) auditIds.add(auditId);
            pending = byChash.values().stream().filter(row -> "missing".equals(row.outcome()))
                .map(QuarantineRestoreOutcome.Row::chash).toList();
        }
        return new QuarantineRestoreOutcome(List.copyOf(byChash.values()), auditIds.isEmpty() ? null : auditIds.get(0),
                                            dryRun, source, nextAfter, List.copyOf(auditIds), List.copyOf(siblings));
    }

    /**
     * linda's ruling: a restore with nothing to restore from still reads its origin's registry row when the request named it by id, in a
     * transaction with the restore's own lock and statement bounds (a bound that trips is the typed busy, {@link #asRestoreBusy}); by label it
     * names no row to guard and opens none. The origin's row was checked unlocked before the siblings were looked up; this is the key share.
     */
    private void readOriginForEmptyRestore(String tenant, String originCollection) {
        if (!dev.nexus.service.db.ExpectedCollectionIds.named(originCollection)) {
            return;
        }
        try {
            tenantScope.withTenant(tenant, ctx -> {
                PgSession.setStatementAndLockBounds(ctx, PgSession.DEFAULT_GC_RESTORE_BOUNDED_STATEMENT_TIMEOUT_MS,
                                                    PgSession.DEFAULT_GC_RESTORE_BOUNDED_LOCK_TIMEOUT_MS);
                GcCollectionReads.enter(ctx, tenant, originCollection);
                return null;
            });
        } catch (RuntimeException e) {
            throw asRestoreBusy(e);
        }
    }

    /** The outcome of a restore with no quarantine sibling to look in: every chash reads missing and no audit row is written. */
    private static QuarantineRestoreOutcome noSiblingOutcome(String[] hex, boolean dryRun, QuarantineRestoreOutcome.Source source,
                                                              String nextAfter) {
        var byChash = new java.util.LinkedHashMap<String, QuarantineRestoreOutcome.Row>();
        for (String h : hex) byChash.putIfAbsent(h, missingRow(h));
        return new QuarantineRestoreOutcome(List.copyOf(byChash.values()), null, dryRun, source, nextAfter, List.of(), List.of());
    }

    /**
     * Folds one sibling's verdict rows into {@code byChash} and returns the gc_audit id the sibling wrote (null when it
     * wrote none). Shared by the per-sibling-transaction loop and the keyed single-transaction one.
     */
    private static Long foldSiblingRows(java.util.Map<String, QuarantineRestoreOutcome.Row> byChash,
                                        org.jooq.Result<?> rows) {
        Long auditId = null;
        for (var r : rows) {
            var reapable = r.get(QUARANTINE_RESTORE_CHUNKS.R_REAPABLE_AFTER);
            byChash.put(r.get(QUARANTINE_RESTORE_CHUNKS.R_CHASH), new QuarantineRestoreOutcome.Row(
                r.get(QUARANTINE_RESTORE_CHUNKS.R_CHASH),
                r.get(QUARANTINE_RESTORE_CHUNKS.R_OUTCOME), r.get(QUARANTINE_RESTORE_CHUNKS.R_NO_MANIFEST),
                reapable == null ? null : reapable.toInstant().toString(),
                r.get(QUARANTINE_RESTORE_CHUNKS.R_REATTACH),
                Boolean.TRUE.equals(r.get(QUARANTINE_RESTORE_CHUNKS.R_ATTACHED)),
                r.get(QUARANTINE_RESTORE_CHUNKS.R_OWNER), r.get(QUARANTINE_RESTORE_CHUNKS.R_OWNER_TITLE),
                r.get(QUARANTINE_RESTORE_CHUNKS.R_POSITION), r.get(QUARANTINE_RESTORE_CHUNKS.R_CHUNK_TITLE),
                r.get(QUARANTINE_RESTORE_CHUNKS.R_REASON), r.get(QUARANTINE_RESTORE_CHUNKS.R_OWNER_ROWS),
                r.get(QUARANTINE_RESTORE_CHUNKS.R_OWNER_CHUNKS)));
            if (auditId == null) auditId = r.get(QUARANTINE_RESTORE_CHUNKS.R_AUDIT_ID);
        }
        return auditId;
    }

    /**
     * RDR-222 (bead nexus-k9kr9): what a keyed {@code /gc/quarantine-restore} call brings into the repository. The
     * request-ledger protocol needs ONE transaction that holds the whole effect and the commit marker, which the
     * per-sibling loop cannot give (each sibling commits on its own), so the keyed form runs every sibling inside a
     * single {@code withTenant} and then calls {@link #marker} with the final outcome in that same transaction.
     *
     * <p>{@code budgetMs} is ONE statement budget for the whole call, measured from {@link #begin} (the sibling
     * resolution and the source read ahead of the transaction count against it). Before each sibling the repository
     * sets {@code statement_timeout} to what is left of it, so the call as a whole stays inside the budget the lease
     * was sized for and not {@code n} times it. A budget that is gone before a sibling starts is the typed busy.
     */
    public record KeyedRestore(LedgerMarker<QuarantineRestoreOutcome> marker, long budgetMs, long startNanos) {
        public KeyedRestore {
            java.util.Objects.requireNonNull(marker, "marker");
        }

        /** A keyed call whose budget starts now. */
        public static KeyedRestore begin(LedgerMarker<QuarantineRestoreOutcome> marker, long budgetMs) {
            return new KeyedRestore(marker, budgetMs, System.nanoTime());
        }

        /** Milliseconds of the budget left (zero or negative when it is spent). */
        long remainingMs() {
            return budgetMs - java.util.concurrent.TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - startNanos);
        }
    }

    /**
     * An outcome with no sibling to restore from (an empty slice, no sibling, an empty selection) still has to settle
     * a keyed call: the ledger row is committed by the marker, and without it the key would read {@code in_flight}
     * until its lease lapsed and the caller would get no body. Unkeyed it is the outcome itself.
     */
    private QuarantineRestoreOutcome markedOnly(String tenant, String originCollection, QuarantineRestoreOutcome outcome,
                                                KeyedRestore keyed) {
        if (keyed == null) {
            readOriginForEmptyRestore(tenant, originCollection);   // no sibling to restore from: a by-id call still reads its origin's row
            return outcome;
        }
        try {
            return tenantScope.withTenant(tenant, ctx -> {
                // P3.5a: the ledger transaction reads the origin's row too (no function ran, so no gate is held and the order is free).
                // Its row read waits for a retiring verb's lock, so it carries the restore's lock and statement bounds like every other
                // transaction of this route (a bound that trips is the typed busy, asRestoreBusy)
                PgSession.setStatementAndLockBounds(ctx, PgSession.DEFAULT_GC_RESTORE_BOUNDED_STATEMENT_TIMEOUT_MS,
                                                    PgSession.DEFAULT_GC_RESTORE_BOUNDED_LOCK_TIMEOUT_MS);
                GcCollectionReads.enter(ctx, tenant, originCollection);
                runAfterSweepSqlHook();
                keyed.marker().mark(ctx, outcome);
                return outcome;
            });
        } catch (RuntimeException e) {
            throw asRestoreBusy(e);
        }
    }

    /**
     * The keyed restore: every sibling inside ONE transaction, then the ledger marker. A busy trip (lock bound,
     * statement bound, deadlock victim, or a spent budget) on ANY sibling rolls the whole transaction back, so
     * nothing moved: the busy exception carries no progress, {@code nothing_moved} is true and {@code audit_ids} is
     * empty, whichever sibling tripped. The same key may be sent again.
     */
    private QuarantineRestoreOutcome restoreAcrossKeyed(String tenant, String originCollection, List<String> siblings,
                                                         String[] hex, String actor, boolean reattach,
                                                         Long sourceAuditId, QuarantineRestoreOutcome.Source source,
                                                         String nextAfter, KeyedRestore keyed) {
        try {
            return GcCollectionReads.attemptRestore(siblings.isEmpty() ? GcCollectionReads.Gate.NONE : GcCollectionReads.Gate.ORIGIN,
                                             originCollection, null, gate -> tenantScope.withTenant(tenant, ctx -> {
                var byChash = new java.util.LinkedHashMap<String, QuarantineRestoreOutcome.Row>();
                for (String h : hex) byChash.putIfAbsent(h, missingRow(h));
                var auditIds = new ArrayList<Long>();
                List<String> pending = new ArrayList<>(byChash.keySet());
                // P3.5a: once per transaction, before any function: the origin's gate in Java (when a sibling will be asked), then its row
                // by id; every sibling call below runs with the row's current label. With no sibling no function runs, no gate is held.
                // The gate and the origin's row read below can wait (for a sweep, for a verb), and they come before any sibling turn sets its
                // bounds: bound them like the rest of the route, by what is left of the call's budget (the function's own gate wait was
                // under these bounds before the gate moved here)
                PgSession.setStatementAndLockBounds(ctx, (int) Math.min(Math.max(1, keyed.remainingMs()), Integer.MAX_VALUE),
                                                    PgSession.DEFAULT_GC_RESTORE_BOUNDED_LOCK_TIMEOUT_MS);
                final String originNow = GcCollectionReads.enter(ctx, tenant,
                    siblings.isEmpty() ? GcCollectionReads.Gate.NONE : GcCollectionReads.Gate.ORIGIN, gate, originCollection, null).origin();
                int index = 0;
                for (String sibling : siblings) {
                    if (pending.isEmpty()) break;
                    index++;
                    var hook = keyedRestoreSiblingHookForTests;
                    if (hook != null) hook.accept(ctx, index);
                    long remaining = keyed.remainingMs();
                    if (remaining <= 0) {
                        throw new QuarantineRestoreBusyException("the restore used up its " + keyed.budgetMs()
                            + " ms time budget before sibling " + index + " of " + siblings.size(), null);
                    }
                    PgSession.setStatementAndLockBounds(ctx, (int) Math.min(remaining, Integer.MAX_VALUE),
                                                        PgSession.DEFAULT_GC_RESTORE_BOUNDED_LOCK_TIMEOUT_MS);
                    GcCollectionReads.beforeMove();
                    var rows = ctx.selectFrom(QUARANTINE_RESTORE_CHUNKS.call(
                            tenant, originNow, sibling, pending.toArray(String[]::new), actor, sourceAuditId,
                            false, reattach))
                        .fetch();
                    Long auditId = foldSiblingRows(byChash, rows);
                    if (auditId != null) auditIds.add(auditId);
                    pending = byChash.values().stream().filter(row -> "missing".equals(row.outcome()))
                        .map(QuarantineRestoreOutcome.Row::chash).toList();
                }
                var outcome = new QuarantineRestoreOutcome(List.copyOf(byChash.values()),
                    auditIds.isEmpty() ? null : auditIds.get(0), false, source, nextAfter, List.copyOf(auditIds),
                    List.copyOf(siblings));
                runAfterSweepSqlHook();
                keyed.marker().mark(ctx, outcome);
                return outcome;
            }));
        } catch (RuntimeException e) {
            throw asRestoreBusy(e);
        }
    }

    /**
     * Test-only seam (nexus-k9kr9): called at the top of each sibling's turn of a keyed restore, inside its one
     * transaction, with the transaction's context and the 1-based sibling number, before the remaining budget is
     * read. A test can sleep it past the budget or read what the transaction has set. Never set by production code.
     */
    private volatile java.util.function.ObjIntConsumer<DSLContext> keyedRestoreSiblingHookForTests;

    /** Test-only: install (or clear with {@code null}) the keyed-restore per-sibling hook. */
    public void setKeyedRestoreSiblingHookForTests(java.util.function.ObjIntConsumer<DSLContext> hook) {
        this.keyedRestoreSiblingHookForTests = hook;
    }

    /**
     * {@code e} as the typed busy when a database error in its cause chain is a lock bound, a statement bound or a
     * deadlock victim; otherwise {@code e} itself (a busy already, a lost ledger marker, a real fault).
     */
    private static RuntimeException asRestoreBusy(RuntimeException e) {
        String state = sqlState(e);
        if (LOCK_NOT_AVAILABLE.equals(state) || QUERY_CANCELED.equals(state) || DEADLOCK_DETECTED.equals(state)) {
            return new QuarantineRestoreBusyException(busyReason(state), e);
        }
        return e;
    }

    private static String busyReason(String state) {
        return LOCK_NOT_AVAILABLE.equals(state)
            ? "a manifest writer or an index run holds the collection's lock"
            : DEADLOCK_DETECTED.equals(state)
                ? "the restore deadlocked with another writer of the same rows (the reaper's expiry, "
                  + "for one) and was chosen as the victim"
                : "the restore ran past its statement time bound";
    }

    private static QuarantineRestoreOutcome.Row missingRow(String chash) {
        return new QuarantineRestoreOutcome.Row(chash, "missing", null, null, null, false, null, null, null, null,
                                                null, null, null);
    }

    /**
     * Runs {@code nexus.quarantine_restore_chunks} for ONE sibling and maps a held lock or a statement that ran past
     * its bound to {@link QuarantineRestoreBusyException}. This statement is one transaction and it rolled back:
     * nothing moved, nothing was attached, no audit row was written BY IT. ({@link #restoreAcross} adds what earlier
     * siblings of the same call had committed.) That is a condition to retry, not a fault, so it gets its own typed
     * answer instead of the opaque 500 an unmapped database error becomes.
     */
    private org.jooq.Result<?> restoreRows(String tenant, String originCollection, String quarantineCollection,
                                            String[] hex, String actor, boolean dryRun, boolean reattach,
                                            Long sourceAuditId) {
        try {
            return GcCollectionReads.attemptRestore(GcCollectionReads.Gate.ORIGIN, originCollection, quarantineCollection, gate -> tenantScope.withTenant(tenant, ctx -> {
                PgSession.setStatementAndLockBounds(ctx, PgSession.DEFAULT_GC_RESTORE_BOUNDED_STATEMENT_TIMEOUT_MS,
                                                    PgSession.DEFAULT_GC_RESTORE_BOUNDED_LOCK_TIMEOUT_MS);
                GcCollectionReads.beforeMove();
                // P3.5a: the origin's gate in Java, the rows by id, then the function with their current labels; a by-id request
                // answers its typed 404 or 409 here, before the function, so there is no 22023 to translate afterwards
                var labels = GcCollectionReads.enter(ctx, tenant, GcCollectionReads.Gate.ORIGIN, gate, originCollection, quarantineCollection);
                return ctx.selectFrom(QUARANTINE_RESTORE_CHUNKS.call(
                        tenant, labels.origin(), labels.sibling(), hex, actor, sourceAuditId, dryRun, reattach))
                   .fetch();
            }));
        } catch (RuntimeException e) {
            throw asRestoreBusy(e);
        }
    }

    private static final String LOCK_NOT_AVAILABLE = "55P03";
    private static final String QUERY_CANCELED = "57014";
    private static final String DEADLOCK_DETECTED = "40P01";

    /** The SQLSTATE of the first {@link java.sql.SQLException} in {@code t}'s cause chain, or null. */
    private static String sqlState(Throwable t) {
        for (int depth = 0; t != null && depth < 32; depth++, t = t.getCause()) {
            if (t instanceof java.sql.SQLException se && se.getSQLState() != null) return se.getSQLState();
        }
        return null;
    }

    /**
     * The restore could not take a lock (or finish a statement) inside its bound, and that statement rolled back.
     * A restore across several quarantine siblings runs one transaction per sibling (nexus-wbfpw.55), so what the
     * call as a whole did depends on where it tripped: on the first sibling nothing moved, nothing was attached and
     * no audit row was written; on a later one the earlier siblings had already committed, and
     * {@link #somethingMoved()} says so, with the {@link #auditIds()} they wrote and the chashes they
     * {@link #movedChashes() moved or attached}. Either way the same call may simply be sent again (a chash an earlier
     * sibling restored reads {@code present}). The route answers it as a typed 503
     * ({@code reason: quarantine_restore_busy}, {@code nothing_moved} true only when nothing had).
     */
    public static final class QuarantineRestoreBusyException extends RuntimeException {
        /** Seconds a client should wait before sending the same call again. */
        public static final int RETRY_AFTER_SECONDS = 5;

        private final String reason;
        private final List<Long> auditIds;
        private final List<String> movedChashes;

        /** The statement that tripped had nothing committed before it in this call. */
        public QuarantineRestoreBusyException(String reason, Throwable cause) {
            this(reason, cause, List.of(), List.of());
        }

        private QuarantineRestoreBusyException(String reason, Throwable cause, List<Long> auditIds,
                                               List<String> movedChashes) {
            super(auditIds.isEmpty()
                ? reason + "; nothing was moved, attached or audited"
                : reason + "; an earlier quarantine sibling of this call had already committed ("
                    + movedChashes.size() + " chunk(s) restored or attached, gc_audit row(s) "
                    + auditIds + "), the rest were not moved. Send the same call again: a chunk already "
                    + "restored reads present, and a chunk kept in quarantine (a rival, an owner mid index run or with a failed run) is kept again", cause);
            this.reason = reason;
            this.auditIds = List.copyOf(auditIds);
            this.movedChashes = List.copyOf(movedChashes);
        }

        /** This exception, carrying what earlier siblings of the same call had already committed. */
        QuarantineRestoreBusyException withProgress(List<Long> auditIds, List<String> movedChashes) {
            return new QuarantineRestoreBusyException(reason, getCause(), auditIds, movedChashes);
        }

        /** True when an earlier sibling of this call had already committed a move or an attach. */
        public boolean somethingMoved() { return !auditIds.isEmpty(); }

        /** The {@code quarantine_restore} gc_audit rows the earlier siblings wrote, in order; empty when none did. */
        public List<Long> auditIds() { return auditIds; }

        /** The chashes the earlier siblings restored or attached; empty when none did. */
        public List<String> movedChashes() { return movedChashes; }
    }

    /**
     * RDR-191 Phase 1: hard-deletes quarantine rows past the grace window —
     * {@code chunk_quarantine.py}'s {@code expire_quarantine}, server-side.
     * Carries the nexus-mr89x safety floor verbatim (see the catalog-023
     * changelog header): {@code refused &gt; 0} means the floor fired and
     * nothing was deleted.
     *
     * <p>This is the CLIENT's expiry (nx index repo). Since vectors-026 it skips
     * the rows the engine reaper moved (metadata {@code quarantined_by =
     * engine-reaper} with {@code reaper_quarantined_at} equal to
     * {@code quarantined_at}) and judges its floor on the untagged rows only,
     * {@code force} included; the engine expires its own rows with
     * {@code reaper_expire_quarantine} (vectors-024-2).
     */
    public record ExpireOutcome(long expired, long refused) {}

    public ExpireOutcome expireQuarantine(String tenant, String quarantineCollection, String originCollection,
                                           String cutoff, double floorFraction, int floorMinChunks,
                                           boolean force) {
        return expireQuarantine(tenant, quarantineCollection, originCollection, cutoff, floorFraction,
                                floorMinChunks, force, 0);
    }

    /**
     * {@link #expireQuarantine(String, String, String, String, double, int, boolean)} with a statement bound
     * ({@code statementTimeoutMs > 0}; 0 is no bound), set as its own statement before the call. The periodic
     * reaper no longer calls this (it expires with {@code reaper_expire_quarantine}); the HTTP route passes 0.
     */
    public ExpireOutcome expireQuarantine(String tenant, String quarantineCollection, String originCollection,
                                           String cutoff, double floorFraction, int floorMinChunks,
                                           boolean force, int statementTimeoutMs) {
        int dim = dimForCollection(tenant, originCollection);
        var rec = GcCollectionReads.attempt(GcCollectionReads.Gate.NONE, originCollection, quarantineCollection, gate -> tenantScope.withTenant(tenant, ctx -> {
            if (statementTimeoutMs > 0) {
                PgSession.setStatementAndLockBounds(ctx, statementTimeoutMs, 2_000);
            }
            GcCollectionReads.beforeMove();
            // P3.5a: gc_expire_quarantine takes no sweep gate, so the rows are read first and it runs with their current labels
            var labels = GcCollectionReads.enter(ctx, tenant, GcCollectionReads.Gate.NONE, originCollection, originCollection, quarantineCollection);
            var expired = ctx.selectFrom(GC_EXPIRE_QUARANTINE.call(
                    dim, tenant, labels.sibling(), labels.origin(), cutoff,
                    floorFraction, floorMinChunks, force))
               .fetchOne();
            return expired;
        }));
        return new ExpireOutcome(rec.get(GC_EXPIRE_QUARANTINE.EXPIRED), rec.get(GC_EXPIRE_QUARANTINE.REFUSED));
    }

    /**
     * One bounded expiry page (RDR-222 Amendment A1, nexus-1579m): {@code expired} is the rows this page deleted
     * (one per model row of a chash), {@code refused} describes the sibling as of this page and is {@code null}
     * when it was not counted ({@code countRefused} false, no floor scan), {@code more} says the page found
     * eligible chashes past its own, and {@code floorRefused} says the floor fired and nothing was deleted.
     * {@code refused} is a {@link Long}, never a primitive: SQL NULL must reach the response as JSON null.
     */
    public record ExpireBoundedOutcome(long expired, Long refused, boolean more, boolean floorRefused) {}

    /**
     * {@link #expireQuarantine} in pages: at most {@code rowLimit} (clamped to 5,000 by the function) distinct
     * chashes per call, in chash order, one commit and one {@code gc_audit} row per call. The statement bound
     * (25 s) and lock bound (2 s) are set HERE as their own statements before the call, for the reason
     * {@link #quarantineOrphansBounded} gives. {@code floorFraction} 1.0 or more skips the floor scan (it can
     * never fire), which is what both client callers send.
     */
    public ExpireBoundedOutcome expireQuarantineBounded(String tenant, String quarantineCollection,
                                                         String originCollection, String cutoff,
                                                         double floorFraction, int floorMinChunks, boolean force,
                                                         int rowLimit, boolean countRefused) {
        return expireQuarantineBounded(tenant, quarantineCollection, originCollection, cutoff, floorFraction,
                                       floorMinChunks, force, rowLimit, countRefused,
                                       dimForCollection(tenant, originCollection), LedgerMarker.none());
    }

    /**
     * As the default-bound form, with the {@link LedgerMarker} the keyed route passes and the origin collection's
     * dimension it already resolved before claiming its ledger row. The marker runs in the page's own
     * transaction, after the function call, so the page's delete and audit row roll back with a lost lease.
     */
    public ExpireBoundedOutcome expireQuarantineBounded(String tenant, String quarantineCollection,
                                                         String originCollection, String cutoff,
                                                         double floorFraction, int floorMinChunks, boolean force,
                                                         int rowLimit, boolean countRefused, int dim,
                                                         LedgerMarker<ExpireBoundedOutcome> marker) {
        return expireQuarantineBounded(tenant, quarantineCollection, originCollection, cutoff, floorFraction,
                                       floorMinChunks, force, rowLimit, countRefused,
                                       PgSession.DEFAULT_GC_EXPIRE_BOUNDED_STATEMENT_TIMEOUT_MS,
                                       PgSession.DEFAULT_GC_EXPIRE_BOUNDED_LOCK_TIMEOUT_MS, dim, marker);
    }

    /** Explicit-bound form, for tests that need a bound shorter than the default. */
    public ExpireBoundedOutcome expireQuarantineBounded(String tenant, String quarantineCollection,
                                                         String originCollection, String cutoff,
                                                         double floorFraction, int floorMinChunks, boolean force,
                                                         int rowLimit, boolean countRefused,
                                                         int statementTimeoutMs, int lockTimeoutMs) {
        return expireQuarantineBounded(tenant, quarantineCollection, originCollection, cutoff, floorFraction,
                                       floorMinChunks, force, rowLimit, countRefused,
                                       statementTimeoutMs, lockTimeoutMs,
                                       dimForCollection(tenant, originCollection), LedgerMarker.none());
    }

    private ExpireBoundedOutcome expireQuarantineBounded(String tenant, String quarantineCollection,
                                                          String originCollection, String cutoff,
                                                          double floorFraction, int floorMinChunks, boolean force,
                                                          int rowLimit, boolean countRefused,
                                                          int statementTimeoutMs, int lockTimeoutMs, int dim,
                                                          LedgerMarker<ExpireBoundedOutcome> marker) {
        return GcCollectionReads.attempt(GcCollectionReads.Gate.SIBLING, originCollection, quarantineCollection, gate -> tenantScope.withTenant(tenant, ctx -> {
            PgSession.setStatementAndLockBounds(ctx, statementTimeoutMs, lockTimeoutMs);
            GcCollectionReads.beforeMove();
            var labels = GcCollectionReads.enter(ctx, tenant, GcCollectionReads.Gate.SIBLING, gate, originCollection, quarantineCollection);
            var rec = ctx.selectFrom(GC_EXPIRE_QUARANTINE_BOUNDED.call(
                    dim, tenant, labels.sibling(), labels.origin(), cutoff,
                    floorFraction, floorMinChunks, force, rowLimit, countRefused))
               .fetchOne();
            runAfterSweepSqlHook();
            var outcome = new ExpireBoundedOutcome(
                rec.get(GC_EXPIRE_QUARANTINE_BOUNDED.EXPIRED), rec.get(GC_EXPIRE_QUARANTINE_BOUNDED.REFUSED),
                rec.get(GC_EXPIRE_QUARANTINE_BOUNDED.MORE), rec.get(GC_EXPIRE_QUARANTINE_BOUNDED.FLOOR_REFUSED));
            marker.mark(ctx, outcome);
            return outcome;
        }));
    }

    /**
     * Metadata-only update on existing chunks - no re-embedding, {@code chunk_text} and
     * {@code embedding} unchanged (frecency reindex path, RDR-152 nexus-enehl).
     *
     * <p>RDR-181 (bead nexus-f0r8p.2): returns the total affected-row count summed
     * across {@code ids} rather than {@code void}. A count lower than {@code ids.size()}
     * means one or more rows no longer exist (e.g. a concurrent delete) — callers that
     * care WHICH ids missed (the have-vector reroute in {@link #upsertChunksInternal})
     * call this once per id so the single-id count is directly the race signal; batch
     * callers (the HTTP {@code update-metadata} endpoint) can use the summed count as
     * a coarser "how many actually existed" signal.
     *
     * <p>Delegates to {@link #updateMetadataWithMissing} — kept as the {@code int}-returning
     * entry point so existing callers (and their tests) are unaffected by nexus-5xn3k.2's
     * addition of the missing-ids report.
     *
     * @param metadatas metadata maps aligned with {@code ids}, each MERGED into its
     *                  stored row (nexus-w94eo; omitted keys are left untouched)
     * @return total rows affected across all {@code ids} (0 to {@code ids.size()})
     */
    public int updateMetadata(String tenant, String collection,
                               List<String> ids,
                               List<Map<String, Object>> metadatas) {
        return updateMetadataWithMissing(tenant, collection, ids, metadatas, List.of()).updated();
    }

    /** {@link #updateMetadata}'s outcome, naming WHICH ids had no matching row. */
    public record MetadataUpdateOutcome(int updated, List<String> missing) {}

    /**
     * nexus-5xn3k.2 (memo §3.6, AC6 engine half): {@link #updateMetadata}'s underlying
     * per-row loop, reporting the SUBSET of {@code ids} that had no matching row (rather
     * than only the summed count). {@code _upsert_skip_reembed}'s stale {@code existing_ids}
     * probe routes ids to this metadata-only path assuming they already have a stored
     * vector; when the probe is stale (the row was deleted between the probe and this call)
     * the metadata-only UPDATE silently drops content that was never actually embedded. The
     * client-side reroute (a full upsert for the missing ids) is a separate bead — this
     * method only makes the misses REPORTABLE via the HTTP {@code /v1/vectors/update-metadata}
     * response's {@code "missing"} field.
     *
     * @param metadatas  metadata maps aligned with {@code ids}, each MERGED into its
     *                   stored row (nexus-w94eo; omitted keys are left untouched)
     * @param deleteKeys top-level metadata keys to strip from every row's STORED value
     *                   before the merge (see {@link #mergeMetadata});
     *                   {@code null}/empty is a no-op — the pre-nexus-w94eo behavior for
     *                   every caller that predates the delete-keys wire field
     * @return updated count (same as {@link #updateMetadata}) plus the missing id subset,
     *         in {@code ids} order (never null; empty when every id existed)
     */
    public MetadataUpdateOutcome updateMetadataWithMissing(String tenant, String collection,
                                                            List<String> ids,
                                                            List<Map<String, Object>> metadatas,
                                                            List<String> deleteKeys) {
        int dim = dimForCollection(tenant, collection);
        if (ids == null || ids.isEmpty()) {
            CollectionRegistry.readRowForEmptyWrite(tenantScope, tenant, collection);   // a by-id call reads its row whatever its batch size
            return new MetadataUpdateOutcome(0, List.of());
        }
        if (ids.size() != metadatas.size()) {
            throw new IllegalArgumentException(
                "ids (" + ids.size() + ") and metadatas (" + metadatas.size()
                + ") must be aligned");
        }
        DimTables.ChunkTable ch = DimTables.CHUNKS.get(dim);
        return tenantScope.withTenant(tenant, ctx -> {
            // RDR-229 P3.5a: the id or the label's row FOR KEY SHARE, before any chunk row; the rows are the row's CURRENT label's
            final String coll = CollectionRegistry.requireForWrite(ctx, tenant, collection).label();
            int affected = 0;
            List<String> missing = new ArrayList<>();
            for (int i = 0; i < ids.size(); i++) {
                int rows = updateMetadataOneRow(ctx, ch, tenant, coll, ids.get(i), metadatas.get(i), deleteKeys,   // coll: the row's CURRENT label (368cf7da04)
                                                gate3);
                affected += rows;
                if (rows == 0) missing.add(ids.get(i));
            }
            return new MetadataUpdateOutcome(affected, missing);
        });
    }

    /**
     * Shallow jsonb MERGE for a chunk-metadata write (nexus-w94eo): {@code current ||
     * incoming}, so a write carrying a SUBSET of keys can no longer erase keys an
     * earlier write set. Every chunk-metadata write path used to REPLACE {@code
     * metadata} wholesale — {@code ON CONFLICT DO UPDATE SET metadata =
     * excluded.metadata}, and the plain metadata-only {@code UPDATE}s below — so a
     * late-committing retry (a 504'd {@code upsert-chunks} attempt the client had
     * already given up on) or an interleaved read-modify-write post-pass could revert
     * a newer write's keys back to an older, incomplete payload's. See the nexus-w94eo
     * diagnosis (T2 {@code nexus/nexus-w94eo-diagnosis}): the streaming PDF pipeline
     * writes a title/extraction_method-less STUB first and fills those keys in later,
     * so it was the write path most exposed to this class of revert.
     *
     * <p>{@code deleteKeys}, when non-empty, removes those top-level keys from the
     * STORED value before the merge, via chained {@code jsonb - text}: the result is
     * {@code (current - k1 - k2 ...) || incoming}. A merge can only ADD or OVERWRITE a
     * key, never retract one by omission, so a caller that must clear a stale key
     * names it here. Because the removal applies to the stored side only, a key named
     * in {@code deleteKeys} that this write ALSO carries lands with the incoming
     * value: one request-level list is safe for a batch whose rows differ in which
     * keys they carry (a full-rewrite writer names every key it dropped as empty on
     * ANY row; rows that kept the key still write it). The motivating key is
     * {@code quality_gate_overridden}: a document that failed the extraction quality
     * gate once and is re-indexed clean under {@code --force} must be able to un-set
     * it, and the writer's own normalize step drops the False value instead of
     * sending it (nexus-y8xjh).
     *
     * @param current    the stored column reference ({@link DimTables.ChunkTable#metadata()}
     *                   or, on the {@code ON CONFLICT} path, the target row before this
     *                   statement)
     * @param incoming   this write's metadata (an {@code EXCLUDED.metadata} reference on
     *                   the {@code ON CONFLICT} path, or a bound JSONB literal on a plain
     *                   {@code UPDATE})
     * @param deleteKeys top-level keys to strip from the stored value before the merge;
     *                   {@code null}/empty strips nothing
     */
    public static org.jooq.Field<JSONB> mergeMetadata(org.jooq.Field<JSONB> current,
                                                       org.jooq.Field<JSONB> incoming,
                                                       List<String> deleteKeys) {
        // jsonb_delete(jsonb, text) and jsonb_concat(jsonb, jsonb) are the pg_catalog
        // functions behind the `-` and `||` operators: typed calls, no SQL template
        // (RawSqlGateTest). The key is cast to text so the (jsonb, text) overload is
        // chosen over (jsonb, VARIADIC text[]).
        org.jooq.Field<JSONB> base = current;
        if (deleteKeys != null) {
            for (String key : deleteKeys) {
                base = DSL.function("jsonb_delete", JSONB.class,
                    base, DSL.cast(DSL.val(key), SQLDataType.CLOB));
            }
        }
        return DSL.function("jsonb_concat", JSONB.class, base, incoming);
    }

    /**
     * RDR-229 P3.1 stage 2b (nexus-p2m1x.17): the registry id of the updated chunk row's OWN collection, for an UPDATE
     * that names no collection column. {@code chunks} carries a NOT VALID CHECK that is evaluated on every row version
     * an UPDATE writes, so a chunk the P3.1 stamp has not reached (collection set, {@code collection_id} NULL) is
     * refused (23514) by any UPDATE that leaves the id alone. Correlated on the row's own {@code (tenant_id,
     * collection)}, so one statement shape serves every row; NULL for {@code ''}, as the CHECK wants.
     *
     * <p>RDR-229 P3.5c, from gate 3 ({@code byId}): the row already carries its id, so the statement keeps it
     * ({@code collection_id = collection_id}, which the CHECK passes) instead of deriving it again from the row's own name, which
     * a one-row rename leaves stale.
     */
    private static Field<Long> rowCollectionId(DimTables.ChunkTable ch) {
        return ch.collectionId();
    }

    /**
     * Ctx-level metadata-only UPDATE for exactly one chash — the shared SQL shape
     * behind {@link #updateMetadata} (its own short transaction, the HTTP
     * frecency-reindex and post-extraction-enrichment paths). {@link
     * #resolveNeedEmbedIdx}'s have-vector branch uses the batched sibling {@link
     * #batchUpdateMetadata} instead (nexus-6yps0), not this per-row method.
     *
     * <p>nexus-w94eo: MERGES {@code metadata} (see {@link #mergeMetadata}) rather than
     * replacing it, after stripping {@code deleteKeys} from the stored value — the HTTP
     * {@code update-metadata} endpoint's wire-level escape for a caller that must
     * retract a key a merge would otherwise leave stuck at its last value.
     *
     * @return rows affected (0 or 1) — 0 means no row currently matches
     *         {@code (collection, chash)} under RLS
     */
    private static int updateMetadataOneRow(DSLContext ctx, DimTables.ChunkTable ch, String tenant,
                                             String collection, String chash,
                                             Map<String, Object> metadata,
                                             List<String> deleteKeys, Gate3 gate3) {
        final boolean byId = gate3.holds();   // RDR-229 P3.5c: read once; from gate 3 the row is selected by id and keeps its id
        // Same NUL defense as upsertChunks: jsonb rejects NUL just like text does
        // (nexus-rvfwj, dual-review M2).
        org.jooq.Field<JSONB> incoming = DSL.val(JSONB.jsonb(toJson(sanitizeNulDeep(metadata))));
        // nexus-wbfpw.43: deliberately does NOT set last_written_at. This is the
        // update-metadata route (frecency stamps, post-extraction enrichment): it
        // annotates a chunk that already exists and re-writes nothing the reaper
        // cares about. Refreshing the grace window here would let any periodic
        // stamp keep a chunk with no live owner alive forever.
        return ctx.update(ch.table())
                  .set(ch.metadata(), mergeMetadata(ch.metadata(), incoming, deleteKeys))
                  .set(CHUNKS.COLLECTION_ID, rowCollectionId(ch))
                  .where(IdOnly.collectionIs(tenant, ch.collectionId(), collection)
                      .and(ch.chash().eq(chash)))
                  .execute();
    }

    /**
     * Batched replacement for the per-row {@link #updateMetadataOneRow} loop
     * {@link #resolveNeedEmbedIdx} used to run over its have-vector/unchanged-text
     * subset (nexus-6yps0, T2 [21552] deep-analysis third finding: the loop plus
     * {@link #selectExistingChashTextCtx}'s unbounded IN list set a 0.024s/chunk
     * floor on an UNCHANGED file's re-index pass — the dominant cost of a no-op
     * re-index, since every chunk paid one full network round trip for its
     * metadata-only UPDATE).
     *
     * <p>SEMANTICS ARE BIT-IDENTICAL to the loop this replaces: each row still gets
     * its own {@code UPDATE ... SET metadata = ? WHERE collection = ? AND chash = ?}
     * statement — same predicate, same {@code sanitizeNulDeep}/{@code toJson} value
     * shape as {@link #updateMetadataOneRow} — under the SAME {@link DSLContext} the
     * caller's {@link TenantScope#withTenant} transaction already stamped (RLS-safe:
     * no BYPASSRLS, no separate connection). The only change is HOW MANY round trips
     * it costs: every statement in one {@link #SOURCE_URI_JOIN_BATCH}-sized page rides
     * a single JDBC batch ({@code ctx.batch(...).execute()}) instead of N separate
     * {@code execute()} calls.
     *
     * <p>Chunked at {@link #SOURCE_URI_JOIN_BATCH} rows per JDBC batch — the same
     * bind-param-budget constant {@link #ownersByChash} already chunks its
     * IN-clause at. A per-row UPDATE batch does not carry an unbounded-IN-clause risk
     * (each statement's bind params are independent of every other statement's), but
     * capping batch SIZE still bounds per-round-trip memory/driver overhead for an
     * unusually large have-vector set, and reusing the existing constant avoids adding
     * a second "what's the right batch size" judgment call to this class.
     *
     * @param ids         full dedup id list (index-aligned with {@code metadatas})
     * @param metadatas   full dedup metadata list (index-aligned with {@code ids})
     * <p>LOCK ORDER (nexus-hxrcm): the indices are re-ordered by CHASH before the
     * batch is built, whatever order the caller passed. Each statement takes one row
     * lock, so two concurrent batches over overlapping chashes in different arrival
     * orders lock the shared rows in opposite orders and one is killed as the
     * deadlock victim (SQLSTATE 40P01) — the same cycle nexus-ps9wb closed for the
     * multi-row INSERT by sorting the dedup list. The direct upsert path already
     * sorts before {@link #resolveNeedEmbedIdx}; the combined-write path
     * ({@code CombinedWriteService.writeManyCombined} phase 2a) fed arrival order and
     * deadlocked six times in the cloud after the v0.1.104 flip. Sorting HERE gives
     * every caller one global lock order and is the contract, not a caller courtesy.
     *
     * @param idxToUpdate indices into {@code ids}/{@code metadatas} to UPDATE; any order
     * @return the SUBSET of {@code idxToUpdate} whose UPDATE affected 0 rows —
     *         {@link #resolveNeedEmbedIdx}'s concurrent-delete race guard (see that
     *         method's javadoc): a chash present at the existence SELECT but gone by
     *         the time this UPDATE runs (concurrent orphan-GC pass) must be rerouted
     *         to need-embed, never silently dropped. Returned in CHASH order (the
     *         order the statements ran), which is the order of {@code idxToUpdate}
     *         only when the caller already sorted; callers only ever {@code addAll}.
     *
     * <p>{@code public} (nexus-4jj40 round 5): {@link
     * dev.nexus.service.db.CombinedWriteService#writeManyCombined} in the
     * {@code dev.nexus.service.db} package reuses this exact primitive for
     * the SAME purpose (a metadata-only refresh for a chash that already
     * has identical stored text), because {@code CatalogRepository.
     * upsertManifestChunkVectors} had NO equivalent: a chash resolved as
     * "already have identical text" there was OMITTED from the resolved map
     * entirely and therefore never written at all (not even a metadata
     * refresh), by original nexus-kl2z6 design. That was fine until a
     * caller's ONLY change between two indexing runs is chunk METADATA (e.g.
     * RDR-200 Phase 1c's {@code section_type} reclassification) with
     * byte-identical chunk text; the combined-write path silently dropped
     * that metadata update on the floor. Calling this shared primitive from
     * both write paths keeps the "identical text -> metadata-only UPDATE,
     * concurrent-delete reroutes to need-embed" contract in exactly one
     * place.
     *
     * <p>Write mode (nexus-w94eo / nexus-y8xjh): {@code deleteKeys == null} REPLACES each row's metadata wholesale, the pre-nexus-w94eo
     * semantics: that is the combined-write caller ({@code CombinedWriteService}) by default, whose insert branch also replaces. A
     * non-null list (possibly empty) MERGES via {@link #mergeMetadata}, stripping the named keys from the stored value first: that is
     * {@link #resolveNeedEmbedIdx}'s have-vector branch of {@code upsert-chunks} and the combined write under its {@code
     * metadata_merge} mode (RDR-223, nexus-z0o2p.13).
     *
     * <p>RDR-229 P3.5c, item 6: each row is selected by the collection's id once {@code gate3} holds and keeps its own id on the SET;
     * {@code tenant} (the one the {@code ctx} is stamped for) names the registry rows the label resolves in, and is unused before
     * gate 3. The gate is a parameter, not a default: the 6- and 7-argument forms that read the name path are gone.
     */
    public static List<Integer> batchUpdateMetadata(DSLContext ctx, DimTables.ChunkTable ch, String tenant,
                                                       String collection, List<String> ids,
                                                       List<Map<String, Object>> metadatas,
                                                       List<Integer> idxToUpdate,
                                                       List<String> deleteKeys, Gate3 gate3) {
        final boolean byId = gate3.holds();
        List<Integer> zeroAffected = new ArrayList<>();
        // nexus-hxrcm: one global lock order — sort the indices by the chash they
        // update (see javadoc). Copy: idxToUpdate may be an unmodifiable view.
        List<Integer> ordered = new ArrayList<>(idxToUpdate);
        ordered.sort(Comparator.comparing(ids::get));
        for (int start = 0; start < ordered.size(); start += SOURCE_URI_JOIN_BATCH) {
            List<Integer> page = ordered.subList(
                start, Math.min(start + SOURCE_URI_JOIN_BATCH, ordered.size()));
            List<org.jooq.Query> queries = new ArrayList<>(page.size());
            for (int idx : page) {
                // Same NUL defense as updateMetadataOneRow/upsertChunks (nexus-rvfwj).
                // Write mode per the javadoc: null deleteKeys REPLACES (combined-write),
                // a list MERGES (upsert-chunks have-vector branch).
                org.jooq.Field<JSONB> incoming =
                    DSL.val(JSONB.jsonb(toJson(sanitizeNulDeep(metadatas.get(idx)))));
                org.jooq.Field<JSONB> value = deleteKeys == null
                    ? incoming
                    : mergeMetadata(ch.metadata(), incoming, deleteKeys);
                // nexus-wbfpw.43: this method has exactly two callers, both client
                // re-writes of a chunk whose text did not change: the have-vector
                // branch of upsert-chunks (resolveNeedEmbedIdx) and the combined
                // write's identical-text branch. A re-index of an unchanged file is
                // this UPDATE and nothing else, so it must restart reapable(c)'s
                // grace window. Do NOT reuse this method for a maintenance or
                // stamping update: it would keep dead chunks alive. Those go through
                // updateMetadataOneRow, which deliberately leaves last_written_at alone.
                queries.add(ctx.update(ch.table())
                               .set(ch.metadata(), value)
                               .set(ch.lastWrittenAt(), DimTables.lastWrittenNow())
                               .set(CHUNKS.COLLECTION_ID, ch.collectionId())   // the stored id wins (row 14); the label's id fills only an unstamped row
                               .where(IdOnly.collectionIs(tenant, ch.collectionId(),
                                                                      collection)
                                   .and(ch.chash().eq(ids.get(idx)))));
            }
            int[] affectedCounts = ctx.batch(queries).execute();
            for (int i = 0; i < page.size(); i++) {
                if (affectedCounts[i] == 0) {
                    zeroAffected.add(page.get(i));
                }
            }
        }
        return zeroAffected;
    }

    /**
     * RDR-181 (bead nexus-f0r8p.1): PK-indexed existence lookup — which of the given
     * chashes already have a stored row (and therefore a stored vector) in
     * {@code (tenant, collection)}. This is the existence-partition primitive behind
     * the embed-skip design (a later bead wires the partition into
     * {@link #upsertChunksInternal}; this method only answers "which chashes are
     * already present").
     *
     * <p>Keys on {@code (collection, chash)} exactly like {@link #delete} and
     * {@link #count} — the same {@code PRIMARY KEY (tenant_id, collection, chash)}
     * the ON CONFLICT target uses (RDR-181 Research Findings), so a batch
     * {@code chash = ANY(?)} over a few hundred keys is a millisecond PK-index
     * lookup. No explicit {@code tenant_id} predicate — RLS scopes the visible rows,
     * the same trust boundary {@link #delete} / {@link #count} already rely on.
     *
     * <p>SQL errors propagate as a {@link RuntimeException} (via
     * {@link TenantScope#withTenant}) — the fail-safe (a SELECT error must never be
     * read as "everything exists", which would silently skip embedding a genuinely
     * new chunk) lives one layer up in {@link #selectExistingChashesOrEmpty}, not
     * here.
     *
     * @param tenant     tenant principal for RLS scoping
     * @param collection four-segment conformant collection name (drives dim dispatch)
     * @param chashes    candidate chunk natural IDs to probe for existence
     * @return the subset of {@code chashes} that already have a stored row; empty
     *         (never null) when {@code chashes} is null or empty — no DB round-trip
     *         is made in that case
     */
    public Set<String> selectExistingChashes(String tenant, String collection,
                                              List<String> chashes) {
        if (chashes == null || chashes.isEmpty()) {
            return Set.of();
        }
        int dim = dimForCollection(tenant, collection);
        DimTables.ChunkTable ch = DimTables.CHUNKS.get(dim);
        final org.jooq.Condition scope = chunkScope(ch, tenant, collection);
        return tenantScope.withTenant(tenant, ctx -> selectExistingChashesCtx(ctx, ch, scope, chashes));
    }

    /**
     * Ctx-level existence SELECT — the shared SQL shape behind both
     * {@link #selectExistingChashes} (its own short transaction) and
     * {@link #resolveNeedEmbedIdx} (same transaction as that method's have-vector
     * UPDATE loop, RDR-181 bead nexus-f0r8p.2).
     */
    private static Set<String> selectExistingChashesCtx(DSLContext ctx, DimTables.ChunkTable ch,
                                                         org.jooq.Condition scope, List<String> chashes) {
        return new HashSet<>(ctx.select(ch.chash())
                                 .from(ch.table())
                                 .where(scope.and(ch.chash().in(chashes)))
                                 .fetch(ch.chash()));
    }

    /**
     * Fail-safe wrapper over {@link #selectExistingChashes} (RDR-181): a SELECT
     * error is treated as "nothing exists" — never as "everything exists". The
     * distinction is load-bearing: mistaking an indeterminate result for "present"
     * would silently skip embedding a genuinely new chunk (permanent data loss on
     * the have-vector path); treating an error as "absent" only costs one redundant
     * embed — exactly today's unconditional-embed behavior, never worse.
     *
     * <p><b>Not on the production hot path.</b> {@link #resolveNeedEmbedIdx} (the
     * method {@link #upsertChunksInternal} actually calls) does NOT call this
     * method — it needs the existing chunk's stored TEXT alongside presence (for
     * the content-divergence guard) and both the existence check and the
     * have-vector UPDATE must share one transaction, so it inlines its own
     * SELECT + its own {@code catch (RuntimeException)} fail-safe (returning
     * {@code null}, meaning "embed everything") rather than composing this
     * method's own separate transaction. This method exists as a public,
     * independently-tested existence-only primitive (see
     * {@code PgVectorEmbedSkipTest#selectExistingChashesOrEmpty_selectErrors_failSafeReturnsEmptySet}
     * for its own fail-safe coverage, and
     * {@code PgVectorEmbedSkipIntegrationTest#resolveNeedEmbedIdx_existenceSelectConnectionFails_failSafeEmbedsEverythingAndWrites}
     * for {@code resolveNeedEmbedIdx}'s independent fail-safe branch) for callers
     * that only need presence, not the full embed-skip transaction contract.
     *
     * @return the subset of {@code chashes} known to exist, or an empty set (not a
     *         propagated exception) if the existence check itself failed
     */
    public Set<String> selectExistingChashesOrEmpty(String tenant, String collection,
                                                      List<String> chashes) {
        try {
            return selectExistingChashes(tenant, collection, chashes);
        } catch (RuntimeException e) {
            log.warn("event=existence_select_failed collection={} count={} fail_safe=embed_all err={}",
                collection, chashes == null ? 0 : chashes.size(), e.toString());
            return Set.of();
        }
    }

    /**
     * Result of {@link #partitionByExistence} — indices (not chashes) into the
     * caller's original batch, so a caller can slice its aligned ids/documents/
     * metadatas lists in lockstep (RDR-181).
     */
    public record ExistencePartition(List<Integer> needEmbedIdx, List<Integer> haveVectorIdx) {}

    /**
     * Result of {@link #resolveNeedEmbedIdx} (RDR-222 Phase 0, bead nexus-ulrjq):
     * {@code needEmbedIdx} is the full finalized set this call will embed and write
     * (original absentees, content-divergent have-vector chashes, and the zero-row
     * have-vector reroute); {@code originalAbsentIdx} is the STRICT SUBSET that was
     * absent at the existence SELECT (i.e. {@code partition.needEmbedIdx()} before
     * the content-divergent/zero-row additions below mutate it). Only that subset
     * feeds the raced-embed count on the final INSERT's {@code RETURNING} — a
     * content-divergent or zero-row-reroute chash is EXPECTED to hit ON CONFLICT
     * (the caller's own prior text/UPDATE already told it the row exists or existed
     * moments ago), so counting it as "raced" would conflate an ordinary re-write
     * with a genuine concurrent-writer collision.
     */
    private record NeedEmbedResolution(List<Integer> needEmbedIdx, Set<Integer> originalAbsentIdx) {}

    /**
     * Pure partition of a chash batch into need-embed vs have-vector indices
     * (RDR-181), given the set of chashes {@link #selectExistingChashesOrEmpty}
     * found present. No DB dependency — deliberately kept separate from the
     * (Testcontainers-only) existence SELECT so the partition logic itself has a
     * fast, hermetic unit test.
     *
     * @param chashes the batch's chashes, in order
     * @param present chashes known to already have a stored row (from
     *                {@link #selectExistingChashesOrEmpty})
     * @return the partition: indices into {@code chashes} needing embed vs already
     *         having a stored vector
     */
    public static ExistencePartition partitionByExistence(List<String> chashes, Set<String> present) {
        List<Integer> need = new ArrayList<>();
        List<Integer> have = new ArrayList<>();
        for (int i = 0; i < chashes.size(); i++) {
            if (present.contains(chashes.get(i))) have.add(i); else need.add(i);
        }
        return new ExistencePartition(need, have);
    }

    /**
     * RDR-181 (bead nexus-f0r8p.2): resolve the finalized need-embed indices for
     * {@link #upsertChunksInternal}'s embed-skip path — the existence SELECT AND the
     * have-vector metadata-only UPDATE-with-reroute loop run inside ONE short
     * transaction ({@link TenantScope#withTenant} opens exactly one connection/
     * transaction for this whole call) that commits before this method returns —
     * i.e. strictly before the caller embeds anything (Technical Design, RDR-181
     * lines ~227-261). Deliberately inlines the SELECT and per-chash UPDATE against a
     * single shared {@link DSLContext} rather than composing the public
     * {@link #selectExistingChashes} / {@link #updateMetadata} methods, each of which
     * opens its OWN transaction — the RDR's "steps 1+3 are one short transaction"
     * requirement is literal, not merely "eventually correct under READ COMMITTED".
     *
     * <p>Race-safety: a chash present at the existence SELECT can still be
     * hard-deleted (concurrent orphan-GC pass) before its have-vector UPDATE runs
     * inside this SAME transaction. That UPDATE's affected-row count catches it — 0
     * rows means the chash is gone, so it is added to the returned need-embed list
     * rather than silently dropped. The have-vector branch is self-healing against
     * this race, never lossy.
     *
     * <p>Content-divergence guard (locked contract:
     * {@code PgVectorRepositoryContractTest#upsert_reUpsertSameChash_updatesInPlace}):
     * a chash's presence is NOT by itself sufficient to skip embedding — the caller's
     * incoming text is compared against the currently stored {@code chunk_text}, and
     * only a BYTE-IDENTICAL match takes the metadata-only path. A re-upsert of the
     * same id with different text (Chroma upsert semantics: any id can be
     * re-upserted with new content) must still re-embed and rewrite {@code
     * chunk_text} — RDR-181's skip is an optimization for the common case where
     * chash is genuinely content-derived, not a license to assume it always is;
     * this method never assumes chash-implies-content on the caller's behalf.
     *
     * <p><b>KNOWN, UNRESOLVED-WITH-CERTAINTY RISK (RDR-181 review, bead
     * nexus-f0r8p.2/.4):</b> this method adds one extra connection checkout per
     * {@code upsertChunksInternal} call (this transaction) on top of the
     * catalog-registration transaction and the final INSERT transaction, all
     * drawn from the SAME shared HikariCP pool. During bead .2's implementation,
     * a full {@code mvn test} run showed 6 transient pool-exhaustion 503s in
     * {@code ChashVectorConcurrencyTest} (a zero-5xx-tolerance stress test,
     * POOL_SIZE=6, 12 threads) attributed to this extra checkout; 3 isolated
     * reruns and a subsequent full-suite rerun were clean, and an independent
     * code-review isolation rerun (66s) also did not reproduce it. Neither the
     * one dirty run nor the clean reruns are strong evidence either way for a
     * stress test built specifically to surface this failure class — treat this
     * as an open risk, not a resolved one, when tuning pool size or investigating
     * 503s under load. See T2 memory {@code nexus-f0r8p-pool-exhaustion-known-risk}
     * (project "nexus") for the full writeup and the recommendation to rerun
     * {@code ChashVectorConcurrencyTest} under load before cutting the engine tag.
     *
     * @return the finalized need-embed indices (original absentees, any have-vector
     *         chash whose stored text differs from the incoming text, plus any
     *         have-vector chash whose metadata-only UPDATE affected 0 rows), paired
     *         with the ORIGINAL-absentee subset alone (RDR-222 Phase 0, bead
     *         nexus-ulrjq — see {@link NeedEmbedResolution}), or {@code null} if the
     *         existence-check transaction itself failed — fail-safe: the caller must
     *         treat {@code null} exactly like "skip the optimization, embed
     *         everything" (today's behavior), never as "nothing needs embedding"
     */
    private NeedEmbedResolution resolveNeedEmbedIdx(String tenant, String collection, int dim,
                                               List<String> dedupIds,
                                               List<String> dedupDocs,
                                               List<Map<String, Object>> dedupMetas,
                                               List<String> deleteKeys) {
        existenceSelectCalls.incrementAndGet();
        DimTables.ChunkTable ch = DimTables.CHUNKS.get(dim);
        try {
            return RenameFollow.run(collection, gate -> tenantScope.withTenant(tenant, ctx -> {
                // nexus-hxrcm residual: the have-vector metadata-only UPDATE below touches
                // rows the superseded-chunk sweep DELETEs and gc_quarantine_orphans moves,
                // both under the EXCLUSIVE half of this key. SHARED here means we wait for a
                // running sweep instead of racing it on a different lock order (40P01).
                // First statement of the transaction, before any row is read or locked.
                // Worst-case wait compounds: sweeps queued ahead (bounded by the client's
                // flush_concurrency) times SWEEP_STATEMENT_TIMEOUT_MS each, not a flat 5 s;
                // see acquireSweepGateShared's javadoc for the formula and why the writer
                // side deliberately has no lock_timeout.
                CatalogRepository.acquireSweepGateShared(ctx, tenant, gate);
                // RDR-229 P3.5a (linda's option (b)): the registry check of a write transaction, right after the advisory gate and
                // before any row is read or written (the lock order of RenameGuard#runRename): the have-vector UPDATE below writes
                // chunks BY LABEL, and a label freed and re-taken while this transaction waited for the gate would land them in the
                // new row. A retired or unknown id answers its typed 409/404 here, not after the UPDATE.
                CollectionRow registered = CollectionRegistry.requireWritable(ctx, tenant, collection);
                // the id is the identity (linda's ruling): a request by id follows a one-row rename that landed after the route
                // boundary, so the rows are found and written under the row's CURRENT label, from this locked read. The gate above was
                // taken by the label this attempt was given; when the row now bears another, the attempt runs again from the top with
                // that label's gate first (RenameFollow), never taking a second gate after the registry read
                final String coll = registered.label();
                RenameFollow.check(gate, registered);
                // RDR-225: the (model, tenant, collection) scope, of the registered row
                final org.jooq.Condition scope = chunkScope(ch, tenant, registered.embeddingModel(), coll, gate3);   // the latched gate: a one-row rename leaves the stored name stale
                Map<String, String> existingText = selectExistingChashTextCtx(ctx, ch, scope, dedupIds);
                ExistencePartition partition = partitionByExistence(dedupIds, existingText.keySet());
                // Test-only interleaving seam (bead nexus-f0r8p.4) — see
                // afterExistencePartitionHookForTests javadoc. Fires AFTER the existence
                // SELECT resolves and BEFORE the have-vector UPDATE loop below, inside
                // this SAME still-open transaction, so a test can pause here while a
                // concurrent GC delete commits on another connection. No-op (null) in
                // production.
                Runnable hook = afterExistencePartitionHookForTests;
                if (hook != null) {
                    hook.run();
                }
                // Mutable working copy: ExistencePartition is an immutable record, and
                // the reroute step ("if 0 rows, move that chash into need-embed") is a
                // mutation partition.needEmbedIdx() cannot express directly.
                List<Integer> needEmbedIdx = new ArrayList<>(partition.needEmbedIdx());
                // RDR-222 Phase 0 (bead nexus-ulrjq): snapshot the ORIGINAL absentee
                // set before the content-divergent/zero-row reroutes below mutate
                // needEmbedIdx further — see NeedEmbedResolution's javadoc for why
                // only this subset counts toward the raced-embed counter.
                Set<Integer> originalAbsentIdx = new HashSet<>(partition.needEmbedIdx());
                // nexus-6yps0: split have-vector into "content-divergent" (routed
                // straight to need-embed below, exactly as before — no UPDATE issued;
                // the insert path rewrites chunk_text/embedding/metadata together) vs
                // "unchanged text" (metadata-only UPDATE candidates). The unchanged
                // subset is UPDATEd in one batched round trip below instead of the
                // former one-`execute()`-per-row loop.
                List<Integer> unchangedIdx = new ArrayList<>(partition.haveVectorIdx().size());
                for (int idx : partition.haveVectorIdx()) {
                    String storedText = existingText.get(dedupIds.get(idx));
                    if (!Objects.equals(storedText, dedupDocs.get(idx))) {
                        // Content-divergence guard (see javadoc): the id already
                        // exists but with DIFFERENT text — this is a genuine content
                        // update, not a redundant re-index. Route to need-embed
                        // exactly like an absent chash; no metadata-only UPDATE is
                        // issued here (the insert path below rewrites chunk_text,
                        // embedding, AND metadata together).
                        needEmbedIdx.add(idx);
                    } else {
                        unchangedIdx.add(idx);
                    }
                }
                // Order note: entries this call appends (the zero-affected reroute
                // subset of unchangedIdx) land AFTER the content-divergent entries
                // added above, rather than interleaved in original haveVectorIdx
                // iteration order the pre-nexus-6yps0 single pass produced. insertIdx
                // (this method's return value, one layer up in upsertChunksInternal)
                // is consumed purely as a SET of indices — each is used independently
                // to slice docsToEmbed / align an embedding — so this reordering is
                // behavior-preserving; see CatalogRepository-sibling PgVectorMetadata
                // BatchParityTest for the exact-row-state parity this must hold instead.
                needEmbedIdx.addAll(
                    batchUpdateMetadata(ctx, ch, tenant, coll, dedupIds, dedupMetas, unchangedIdx,   // coll: the row's CURRENT label (368cf7da04)
                            deleteKeys == null ? List.of() : deleteKeys, gate3));
                return new NeedEmbedResolution(needEmbedIdx, originalAbsentIdx);
            }));
        } catch (RuntimeException e) {
            // a request by id whose id is gone or retired, or a retired name, answers its typed refusal: embedding everything
            // for a write that cannot land would only spend the embed
            dev.nexus.service.db.CollectionIdRefusals.rethrowIfRefusal(e);
            log.warn("event=existence_partition_failed collection={} count={} fail_safe=embed_all err={}",
                    collection, dedupIds.size(), e.toString());
            return null;
        }
    }

    /**
     * Ctx-level existence + stored-text lookup — like {@link #selectExistingChashesCtx}
     * but also returns each present chash's currently stored {@code chunk_text}, so
     * {@link #resolveNeedEmbedIdx} can detect the content-divergence case (same id,
     * different text) without a second round trip.
     */
    private static Map<String, String> selectExistingChashTextCtx(DSLContext ctx, DimTables.ChunkTable ch,
                                                                    org.jooq.Condition scope, List<String> chashes) {
        Map<String, String> out = new HashMap<>();
        // nexus-6yps0: bound the IN-clause bind-param budget at SOURCE_URI_JOIN_BATCH,
        // the same constant ownersByChash already chunks its own chash IN-clause
        // at — an unbounded chash().in(chashes) here was the other half of the
        // 0.024s/chunk floor this bead closes (the per-row updateMetadataOneRow loop
        // was the other), on a call site RDR-181 added without this bound.
        for (int start = 0; start < chashes.size(); start += SOURCE_URI_JOIN_BATCH) {
            List<String> batch = chashes.subList(start, Math.min(start + SOURCE_URI_JOIN_BATCH, chashes.size()));
            ctx.select(ch.chash(), ch.chunkText())
               .from(ch.table())
               .where(scope.and(ch.chash().in(batch)))
               .fetch()
               .forEach(r -> out.put(r.value1(), r.value2()));
        }
        return out;
    }

    /**
     * RDR-108 manifest join: resolve a catalog document's chunks in-database via
     * {@code catalog_documents.tumbler -> catalog_document_chunks(collection, chash) ->
     * chunks_<dim>}, ordered by manifest {@code position}.
     *
     * <p>Shared-chash semantics: two manifest positions pointing at the same chash return
     * two rows (the manifest preserves position; identical text collapses to one chunk row
     * by design - CLAUDE.md Catalog/T3 split).
     *
     * @param tenant  tenant principal for RLS scoping
     * @param tumbler the catalog document's tumbler
     * @return one row per manifest position, ordered by position ascending; each row
     *         carries {@code position}, {@code chash}, {@code chunk_text}, {@code collection}
     * @throws IllegalStateException if the tumbler does not resolve to a visible catalog
     *                               document, or any manifest row's {@code (collection,
     *                               chash)} does not resolve to a chunk row - fail loud,
     *                               never a silently partial document (application-enforced
     *                               referential check, T2 nexus_rdr/155-manifest-fk-decision)
     */
    // TOMBSTONE-EXEMPT (nexus-mqd6t): the CATALOG_DOCUMENT_CHUNKS manifest read
    // below (step 2) carries no filter of its own -- it is gated by the
    // PRECEDING live-document existence check (step 1): a tombstoned or
    // unknown tumbler throws IllegalStateException before the manifest select
    // ever runs. See TombstoneFilterGateTest.TOMBSTONE_EXEMPT.
    public List<Map<String, Object>> fetchDocumentChunks(String tenant, String tumbler) {
        return tenantScope.withTenant(tenant, ctx -> {
            // 1. The document must be visible under RLS. A foreign tenant's tumbler is
            //    indistinguishable from an unknown one (no existence leak).
            // nexus-mqd6t (audit sibling): + deleted_at IS NULL. A tombstoned
            // document must not serve its chunk TEXT either — this read is the
            // document-content surface, and without the predicate a deleted
            // document stayed fully readable here while /show returned 404.
            Integer doc = ctx.select(DSL.one()).from(CATALOG_DOCUMENTS)
                             .where(CATALOG_DOCUMENTS.TUMBLER.eq(tumbler)
                                    .and(CATALOG_DOCUMENTS.DELETED_AT.isNull()))
                             .fetchOne(0, Integer.class);
            if (doc == null) {
                throw new IllegalStateException(
                    "tumbler '" + tumbler + "' does not resolve to a visible catalog document");
            }

            // 2. Manifest rows in position order.
            // RDR-229 P3.5c: from gate 3 the collection a manifest row names is the registry's label of its collection_id
            // (a NULL id is no collection: the row reads as having none and refuses below), never the row's own name.
            var manifest = ctx.select(CATALOG_DOCUMENT_CHUNKS.POSITION,
                                      ChashHex.hex(CATALOG_DOCUMENT_CHUNKS.CHASH),
                                      CollectionSelector.labelOf(CATALOG_DOCUMENT_CHUNKS.TENANT_ID,
                                                                 CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID))
                              .from(CATALOG_DOCUMENT_CHUNKS)
                              .where(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq(tumbler))
                              .orderBy(CATALOG_DOCUMENT_CHUNKS.POSITION.asc())
                              .fetch();
            if (manifest.isEmpty()) {
                return List.of();
            }

            // 3. Resolve chunk text per collection group (each collection dispatches to
            //    its own chunks_<dim> table).
            Map<String, Set<String>> chashesByCollection = new LinkedHashMap<>();
            for (var m : manifest) {
                String col = m.value3();
                if (col == null || col.isBlank()) {
                    throw new IllegalStateException(
                        "manifest row for doc '" + tumbler + "' position "
                        + m.value1()
                        + " has no collection - cannot dispatch to a chunks_<dim> table"
                        + " (pre-migration manifest rows are resolved by the Phase 5 ETL)");
                }
                chashesByCollection.computeIfAbsent(col, k -> new LinkedHashSet<>())
                                   .add(m.value2());
            }

            Map<String, Map<String, String>> textByColThenChash = new HashMap<>();
            for (Map.Entry<String, Set<String>> e : chashesByCollection.entrySet()) {
                String col = e.getKey();
                int dim = dimForCollection(tenant, col);
                DimTables.ChunkTable ch = DimTables.CHUNKS.get(dim);
                var chunks = ctx.select(ch.chash(), ch.chunkText()).from(ch.table())
                                .where(chunkScope(ch, tenant, col).and(ch.chash().in(e.getValue())))
                                .fetch();
                Map<String, String> byChash =
                    textByColThenChash.computeIfAbsent(col, k -> new HashMap<>());
                for (var c : chunks) {
                    byChash.put(c.value1(), c.value2());
                }
            }

            // 4. Walk the manifest in position order; any unresolved (collection, chash)
            //    fails loud - never a silently partial document.
            List<Map<String, Object>> rows = new ArrayList<>(manifest.size());
            for (var m : manifest) {
                Integer position = m.value1();
                String chash     = m.value2();
                String col       = m.value3();
                Map<String, String> byChash = textByColThenChash.get(col);
                String text  = byChash != null ? byChash.get(chash) : null;
                if (text == null) {
                    throw new IllegalStateException(
                        "manifest row for doc '" + tumbler + "' position "
                        + position + " references (" + col + ", "
                        + chash + ") which has no chunk row - refusing to return a"
                        + " partial document (application-enforced referential check)");
                }
                Map<String, Object> row = new LinkedHashMap<>();
                row.put("position",   position);
                row.put("chash",      chash);
                row.put("chunk_text", text);
                row.put("collection", col);
                rows.add(row);
            }
            return rows;
        });
    }

    // -- Internal helpers -------------------------------------------------------

    /**
     * nexus-bq06h: run an index-ordered vector fetch and, if it returned NO
     * rows, run it AGAIN with index scans disabled for the transaction so the
     * filtered rows are ordered exactly. An HNSW scan under a selective filter
     * (one small collection on the shared index, a narrow metadata predicate)
     * can exhaust {@code hnsw.max_scan_tuples} admitting nothing and return
     * EMPTY, silently. Empty is the trigger, not "fewer than asked": a filter
     * that genuinely matches fewer rows than {@code nResults} is the common,
     * correct case and must not pay a second scan on every call
     * (substantive-critic, 2026-09-03). A short-but-non-empty starved result
     * is a known residual of this minimum fix for a chunk-row predicate (a manifest predicate's short page is
     * re-run, see the {@code rerunWhenShort} overload, nexus-6pfgb.61), as is the re-run's own
     * statement_timeout budget: a call that starves AND whose exact re-run is
     * slow can take up to two bounds, never unbounded. {@code /search} is the exception (search-503): its re-run, empty
     * page or short, draws on one {@link SearchStatementBudget}, so the whole call takes at most one bound.
     */
    private static <R extends Result<? extends Record>> R exactOnUnderReturn(
            DSLContext ctx, int nResults, java.util.function.Supplier<R> fetch) {
        return exactOnUnderReturn(ctx, nResults, fetch, null);
    }

    /**
     * As above; {@code rebindTimeoutMs}, when non-null, is consulted once just before the exact
     * re-run and its value becomes the statement bound for that re-run (a fan-out arm's remaining
     * request budget shrinks while its first attempt runs; nexus-tu8wp.1). It may throw to refuse
     * the re-run, which rolls the arm's transaction back.
     */
    private static <R extends Result<? extends Record>> R exactOnUnderReturn(
            DSLContext ctx, int nResults, java.util.function.Supplier<R> fetch,
            java.util.function.IntSupplier rebindTimeoutMs) {
        return exactOnUnderReturn(ctx, nResults, fetch, rebindTimeoutMs, false);
    }

    /**
     * As above; {@code rerunWhenShort} (nexus-6pfgb.61, RDR-236 assumption A8) also re-runs a page that is
     * NON-EMPTY but holds fewer than {@code nResults} rows. It is set only for a statement that carries a manifest
     * predicate ({@code manifest_search_<dim>}): there the predicate runs inside the HNSW scan, which stops at
     * {@code hnsw.max_scan_tuples} (or its memory budget), so a rare label whose chunks rank past the cap yields the
     * ones the walk reached and silently drops the rest. A page that is short because the filter genuinely matches
     * fewer rows looks the same at this point, so a bounded manifest count tells them apart (nexus-8ptg4, {@link
     * #manifestQualifying}): if the chunks the predicate admits are no more than the rows already on the page, the
     * page is complete and the re-run is skipped. Otherwise the re-run is ONE exact statement over a collection the
     * router sent down the HNSW route (more than the router threshold, 20,000 rows by default), the same cost class
     * as the walk that came up short. Measured at 220,000 chunks: the re-run 3.6-4.0 s, the count 610 ms when the
     * filter admits a few chunks and under 12 ms when it admits more than the cap. Below the threshold route (a)'s
     * router already ran the exact plan and this is never reached. The route (b) functions have no router
     * (nexus-6pfgb.41): the planner picks the plan, so a short page can reach this on a small collection too, and then
     * the count, not the collection size, decides whether the re-run is paid.
     *
     * <p>The empty case keeps its contract (the re-run's failure propagates). The short-page re-run is a
     * REPAIR of a page that is already usable, so it runs under a savepoint and a failure of it (a statement timeout
     * on a very large collection, most likely) returns the page in hand and logs, instead of turning a partial
     * answer into an error. The one failure it does not absorb is a fan-out arm's deadline (nexus-8ptg4): with a
     * {@code rebindTimeoutMs}, a re-run (or manifest count) that the arm's bound cancels, or that the supplier refuses
     * because the budget is spent, propagates, so the fan-out marks the arm timed out instead of serving the short page.
     */
    private static <R extends Result<? extends Record>> R exactOnUnderReturn(
            DSLContext ctx, int nResults, java.util.function.Supplier<R> fetch,
            java.util.function.IntSupplier rebindTimeoutMs, boolean rerunWhenShort) {
        return exactOnUnderReturn(ctx, nResults, fetch, rebindTimeoutMs, rerunWhenShort, null, null);
    }

    /**
     * As above; {@code tenant} and {@code collection} only name the statement in the short-page re-run's log lines,
     * so the cost of a re-run is attributable (they may be null). Package-visible so the failure path can be pinned
     * against a real transaction ({@code ShortPageRerunFailureTest}).
     */
    static <R extends Result<? extends Record>> R exactOnUnderReturn(
            DSLContext ctx, int nResults, java.util.function.Supplier<R> fetch,
            java.util.function.IntSupplier rebindTimeoutMs, boolean rerunWhenShort, String tenant, String collection) {
        return exactOnUnderReturn(ctx, nResults, fetch, rebindTimeoutMs, rerunWhenShort, tenant, collection, null);
    }

    /**
     * As above; {@code qualifyingUpTo} (nexus-8ptg4) tells a page that is short because the filter genuinely matches
     * few rows from one the scan cut short. Given a cap it returns how many chunks the statement's manifest predicate
     * admits, counted only up to the cap, and it must never under-count (it may over-count). The short page is re-run
     * only if that count exceeds the rows already on the page; at or below it the page holds every qualifying chunk
     * and the O(collection) re-run has nothing to add. Null keeps the re-run unconditional. See {@link
     * #manifestQualifying}.
     */
    static <R extends Result<? extends Record>> R exactOnUnderReturn(
            DSLContext ctx, int nResults, java.util.function.Supplier<R> fetch,
            java.util.function.IntSupplier rebindTimeoutMs, boolean rerunWhenShort, String tenant, String collection,
            java.util.function.IntUnaryOperator qualifyingUpTo) {
        R first = fetch.get();
        boolean empty = first.isEmpty();
        if (!empty && !(rerunWhenShort && first.size() < nResults)) {
            return first;
        }
        if (!empty) {
            return shortPageRerun(ctx, nResults, fetch, rebindTimeoutMs, first, tenant, collection, qualifyingUpTo);
        }
        if (qualifyingUpTo != null
                && manifestAdmitsNothing(ctx, nResults, rebindTimeoutMs, tenant, collection, qualifyingUpTo)) {
            // nexus-zk7rw (nexus-bq06h): the manifest admits no chunk at all, so the exact re-run, which can only return
            // rows the manifest admits, has nothing to find either; the empty page is the answer.
            return first;
        }
        PgSession.disableIndexScanForExactFallback(ctx);
        if (rebindTimeoutMs != null) {
            PgSession.setLocal(ctx, "statement_timeout", Integer.toString(rebindTimeoutMs.getAsInt()));
        }
        R exact = fetch.get();
        EXACT_FALLBACKS.incrementAndGet();
        log.info("event=vector_exact_fallback indexed_rows={} exact_rows={} n_results={}",
                 first.size(), exact.size(), nResults);
        return exact;
    }

    /** The exact re-run of a short, non-empty page; see {@link #exactOnUnderReturn}. */
    private static <R extends Result<? extends Record>> R shortPageRerun(
            DSLContext ctx, int nResults, java.util.function.Supplier<R> fetch,
            java.util.function.IntSupplier rebindTimeoutMs, R first, String tenant, String collection,
            java.util.function.IntUnaryOperator qualifyingUpTo) {
        java.sql.Savepoint[] taken = new java.sql.Savepoint[1];
        ctx.connection(conn -> taken[0] = conn.setSavepoint());
        // search-503: the single-statement search's budget bounds the repair like an arm's does, but its cancel or refusal
        // is not an arm deadline: the repair is best-effort, so the page in hand is served (the failure branch below).
        final boolean arm = rebindTimeoutMs != null && !(rebindTimeoutMs instanceof SearchStatementBudget);
        // True while the manifest count (not the re-run) is the statement in flight, so an arm deadline is counted
        // against the one that met it.
        boolean counting = false;
        try {
            if (qualifyingUpTo != null) {
                // nexus-8ptg4: ask the manifest, bounded, whether the page already holds every chunk the predicate
                // admits. The count runs BEFORE index scans are turned off, so it reads the manifest by its keys.
                counting = true;
                // nexus-h7kw2: the count has its own budget; one it spends answers "unknown" and the page re-runs.
                ShortPageCountBudget.Bound bound = ShortPageCountBudget.apply(ctx, rebindTimeoutMs);
                int hits = qualifyingHits(ctx, ShortPageCountBudget.watch(bound, qualifyingUpTo, tenant, collection),
                                          first.size() + 1, taken[0], arm && !bound.budgetBinds(),
                                          tenant, collection);
                ShortPageCountBudget.restore(ctx, bound);
                if (hits <= first.size()) {
                    SHORT_PAGE_SKIPS.incrementAndGet();
                    log.info("event=vector_short_page_complete tenant={} collection={} page_rows={} qualifying={} n_results={}",
                             tenant, collection, first.size(), hits, nResults);
                    ctx.connection(conn -> conn.releaseSavepoint(taken[0]));
                    return first;
                }
                counting = false;
            }
            PgSession.disableIndexScanForExactFallback(ctx);
            if (rebindTimeoutMs != null) {
                PgSession.setLocal(ctx, "statement_timeout", Integer.toString(rebindTimeoutMs.getAsInt()));
            }
            long start = System.nanoTime();
            R exact = fetch.get();
            SHORT_PAGE_RERUNS.incrementAndGet();
            log.info("event=vector_short_page_rerun tenant={} collection={} indexed_rows={} exact_rows={} n_results={} rerun_ms={}",
                     tenant, collection, first.size(), exact.size(), nResults, (System.nanoTime() - start) / 1_000_000);
            ctx.connection(conn -> conn.releaseSavepoint(taken[0]));
            return exact.size() >= first.size() ? exact : first;
        } catch (RuntimeException e) {
            if (arm && isArmDeadline(e)) {
                // nexus-8ptg4: a fan-out arm hands in a rebind supplier, and the bound it sets is the arm's remaining
                // request or fan-out budget. A re-run that bound cancelled, or that the supplier refused because the
                // budget was already spent, means the arm ran out of time, and the short page in hand is not that
                // arm's answer: it propagates, and the fan-out settles it as the arm timing out (settleArmFailure),
                // the same as a first attempt the bound cancels. The transaction is the arm's own and ends with it.
                // The count and the re-run keep separate counters: they cost different things and a bound that
                // cancels the count says the arm had no room for even the cheap statement.
                (counting ? SHORT_PAGE_COUNT_DEADLINES : SHORT_PAGE_RERUN_DEADLINES).incrementAndGet();
                log.warn("event={} tenant={} collection={} indexed_rows={} n_results={} error={}",
                         counting ? "vector_short_page_count_deadline" : "vector_short_page_rerun_deadline",
                         tenant, collection, first.size(), nResults, String.valueOf(e.getMessage()).replace('\n', ' '));
                throw e;
            }
            try {
                ctx.connection(conn -> {
                    conn.rollback(taken[0]);
                    conn.releaseSavepoint(taken[0]);
                });
            } catch (RuntimeException rollbackFailure) {
                // The transaction is unusable; the caller's own commit will surface it. Do not mask the cause.
                log.warn("event=vector_short_page_rerun_rollback_failed error={}", rollbackFailure.getMessage());
                throw e;
            }
            log.warn("event=vector_short_page_rerun_failed tenant={} collection={} indexed_rows={} n_results={} error={}",
                     tenant, collection, first.size(), nResults, String.valueOf(e.getMessage()).replace('\n', ' '));
            return first;
        }
    }

    /**
     * Whether the manifest predicate admits no chunk at all, asked of an EMPTY page before its exact re-run
     * (nexus-zk7rw, nexus-bq06h). The count is bounded at one: it stops at the first chunk the predicate admits. A count
     * of zero means the re-run, whose rows are a subset of what the count admits, would be empty too. A count that fails
     * for a reason other than a fan-out arm's deadline is "unknown" and the re-run runs, as it did before the count; the
     * arm's deadline propagates, as it does for a short page. The count runs under a savepoint so its failure does not
     * leave the transaction aborted for the re-run that follows.
     */
    private static boolean manifestAdmitsNothing(DSLContext ctx, int nResults,
                                                 java.util.function.IntSupplier rebindTimeoutMs, String tenant,
                                                 String collection,
                                                 java.util.function.IntUnaryOperator qualifyingUpTo) {
        java.sql.Savepoint[] taken = new java.sql.Savepoint[1];
        ctx.connection(conn -> taken[0] = conn.setSavepoint());
        try {
            ShortPageCountBudget.Bound bound = ShortPageCountBudget.apply(ctx, rebindTimeoutMs);
            int hits = qualifyingHits(ctx, ShortPageCountBudget.watch(bound, qualifyingUpTo, tenant, collection), 1,
                                      taken[0], rebindTimeoutMs != null && !bound.budgetBinds(), tenant, collection);
            ShortPageCountBudget.restore(ctx, bound);
            if (hits == 0) {
                SHORT_PAGE_SKIPS.incrementAndGet();
                log.info("event=vector_short_page_complete tenant={} collection={} page_rows=0 qualifying=0 n_results={}",
                         tenant, collection, nResults);
            }
            ctx.connection(conn -> conn.releaseSavepoint(taken[0]));
            return hits == 0;
        } catch (RuntimeException e) {
            if (rebindTimeoutMs != null && isArmDeadline(e)) {
                SHORT_PAGE_COUNT_DEADLINES.incrementAndGet();
                log.warn("event=vector_short_page_count_deadline tenant={} collection={} indexed_rows=0 n_results={} error={}",
                         tenant, collection, nResults, String.valueOf(e.getMessage()).replace('\n', ' '));
            }
            throw e;
        }
    }

    /**
     * The bounded qualifying count for a short page, or {@link Integer#MAX_VALUE} (unknown: re-run) when the count
     * itself failed for a reason other than the arm's deadline. A failed statement leaves the transaction aborted, so
     * the savepoint is rolled back after the failure is logged; if the rollback fails too, that failure escapes with the
     * count's failure attached as suppressed.
     */
    private static int qualifyingHits(DSLContext ctx, java.util.function.IntUnaryOperator qualifyingUpTo, int cap,
                                      java.sql.Savepoint taken, boolean fanOutArm, String tenant, String collection) {
        try {
            return qualifyingUpTo.applyAsInt(cap);
        } catch (RuntimeException e) {
            if (fanOutArm && isArmDeadline(e)) {
                throw e;
            }
            // Log the count's own failure first, so it is on record whatever the rollback does.
            log.warn("event=vector_short_page_count_failed tenant={} collection={} cap={} error={}",
                     tenant, collection, cap, String.valueOf(e.getMessage()).replace('\n', ' '));
            try {
                ctx.connection(conn -> conn.rollback(taken));
            } catch (RuntimeException rollbackFailure) {
                // The transaction is unusable and this failure escapes; the count's failure rides along as suppressed.
                rollbackFailure.addSuppressed(e);
                throw rollbackFailure;
            }
            return Integer.MAX_VALUE;
        }
    }

    /**
     * The bounded count of chunks a manifest predicate admits for {@link #exactOnUnderReturn}'s short-page check
     * (nexus-8ptg4): {@code manifest_qualifying_hits} (vectors-047, -052) over the statement's own collections, model,
     * tenant, chunk-row where and manifest predicate, counted only up to the cap it is given. It never under-counts, so
     * a page with as many rows as this count has every qualifying chunk. {@code queryText}, the text gate of a hybrid
     * statement's dense branch, is applied as {@code manifest_search_<dim>} applies it (nexus-zk7rw), so a page the gate
     * leaves short is not read as one the scan cap cut short; null (every other statement) applies none, which can only
     * raise the count. The route (b) and plain route (a) statements pass null.
     *
     * <p>{@code distinctChunks} says what grain the page it is compared with has. A route (a) page
     * ({@code manifest_search_<dim>}) is one row per chunk, so the count is of distinct (collection, chash) and a chunk
     * with several qualifying owners counts once (nexus-zk7rw). A route (b) page is one row per owner, so its count stays
     * a count of occurrences: a distinct count there could fall below the page and skip a re-run it needs. The distinct
     * count is {@link #distinctQualifying}'s: a read of at most the cap, widened to twice the cap only when that read
     * held repeats (nexus-h7kw2).
     */
    private static java.util.function.IntUnaryOperator manifestQualifying(DSLContext ctx, CollectionSelector sel,
                                                                         WherePlan wherePlan, String model,
                                                                         String tenant, boolean distinctChunks,
                                                                         String queryText) {
        ManifestPushdown.Plan m = wherePlan.manifest();
        // RDR-229 P3.5c: from gate 3 the count is manifest_qualifying_hits_by_id over the ids; its chunk_collection is the
        // registry's label, its chunk_collection_id the id, and the distinct key is (collection, chash) as before.
        java.util.function.IntFunction<Result<?>> read = sel.byId()
            ? fetchCap -> ctx.selectFrom(MANIFEST_QUALIFYING_HITS_BY_ID.call(
                sel.idArray(), wherePlan.containment(), wherePlan.jsonPath(), m.containment(), m.jsonPath(),
                fetchCap, model, tenant, queryText, wherePlan.excludeSensitive())).fetch()
            : fetchCap -> ctx.selectFrom(MANIFEST_QUALIFYING_HITS.call(
                sel.nameArray(), wherePlan.containment(), wherePlan.jsonPath(), m.containment(), m.jsonPath(),
                fetchCap, model, tenant, queryText, wherePlan.excludeSensitive())).fetch();
        if (!distinctChunks) {
            return cap -> read.apply(cap).size();
        }
        return cap -> distinctQualifying(cap, fetchCap -> {
            Result<?> rows = read.apply(fetchCap);
            List<String> keys = new ArrayList<>(rows.size());
            for (Record r : rows) {
                // by column name: the row is the name function's or its _by_id twin's, whose generated field constants differ
                keys.add(r.get("chunk_collection", String.class) + "/"
                         + java.util.HexFormat.of().formatHex(r.get("chunk_chash", byte[].class)));
            }
            return keys;
        });
    }

    /**
     * The count of distinct chunks a route (a) short page is compared with, counted up to {@code cap} (nexus-zk7rw,
     * nexus-h7kw2).
     * {@code readKeys} reads the first {@code n} qualifying (collection, chash) keys of the streaming
     * {@code manifest_qualifying_hits}, one per qualifying owner, so a chunk with several owners repeats. The function
     * cannot dedupe without reading every qualifying occurrence, so the count is made on the caller's side:
     * <ol>
     *   <li>Read {@code cap} keys. Fewer than {@code cap} means the function ran out, and the distinct count of what came
     *       back is exact.</li>
     *   <li>{@code cap} keys that are {@code cap} distinct chunks: the count is at least the cap, and that is the answer
     *       (the caller compares it with a page one row shorter than the cap).</li>
     *   <li>{@code cap} keys with repeats are fewer than {@code cap} chunks, which does not say whether more chunks
     *       follow. Only then read {@code 2 * cap}: fewer keys than that and the function has run out, so the distinct
     *       count is exact; a read that fills the bound saw a lower bound, and a lower bound under the cap is raised to
     *       the cap (an over-count, which only costs a re-run, never a skipped one).</li>
     * </ol>
     * The common page (a label whose chunks have one owner each) is decided by the first read; reading {@code 2 * cap}
     * eagerly cost +55% on a mid-sized label that re-runs anyway (nexus-zk7rw review r1). The price is on a page that
     * does widen, which now reads {@code cap} and then {@code 2 * cap}: at most twice what the eager read cost. A {@code cap} above half of
     * {@link Integer#MAX_VALUE} cannot be doubled and answers the cap.
     */
    static int distinctQualifying(int cap, java.util.function.IntFunction<List<String>> readKeys) {
        List<String> keys = readKeys.apply(cap);
        int distinct = new java.util.HashSet<>(keys).size();
        if (keys.size() < cap) {
            return distinct;
        }
        if (distinct >= cap || cap > Integer.MAX_VALUE / 2) {
            return cap;
        }
        QUALIFYING_WIDENS.incrementAndGet();
        int bound = 2 * cap;
        keys = readKeys.apply(bound);
        distinct = new java.util.HashSet<>(keys).size();
        return keys.size() < bound ? distinct : Math.max(distinct, cap);
    }

    /** Count of distinct-chunk counts whose first read held repeats and was widened to twice the cap (nexus-h7kw2). */
    private static final java.util.concurrent.atomic.AtomicLong QUALIFYING_WIDENS =
        new java.util.concurrent.atomic.AtomicLong();

    /** Package-visible for tests, same shape as {@link #shortPageRerunCount()}. */
    public static long qualifyingWidenCount() {
        return QUALIFYING_WIDENS.get();
    }

    /**
     * Whether {@code t} is a fan-out arm's deadline: the statement bound cancelling a statement (SQLSTATE 57014), or
     * the arm's budget refused in its typed shape ({@link FanoutBudgetSpentException}, {@link
     * RequestDeadlineExceededException}), found anywhere in the cause chain.
     */
    private static boolean isArmDeadline(Throwable t) {
        int depth = 0;
        for (Throwable c = t; c != null && depth < 32; c = c.getCause(), depth++) {
            if (c instanceof FanoutBudgetSpentException || c instanceof RequestDeadlineExceededException) {
                return true;
            }
            if (c instanceof java.sql.SQLException sql && QUERY_CANCELED.equals(sql.getSQLState())) {
                return true;
            }
        }
        return false;
    }

    /**
     * {@link #exactOnUnderReturn} combined with a generated function-table SELECT
     * (nexus-zrcj7). {@code fn}'s static type at every call site
     * ({@link #searchWithTokens}) is the switch-unified {@code Table<?>} the
     * combined-query dispatch idiom already uses ({@link #runCombinedQuery} et al.) —
     * passing that wildcard-typed value as an ARGUMENT here (rather than closing over
     * it inside a {@code Supplier<R>} lambda passed directly to
     * {@link #exactOnUnderReturn}) lets Java's capture conversion bind a real type
     * parameter {@code R} at the call site, which a wildcard flowing through two
     * chained generic-method invocations cannot reliably do.
     */
    private static <R extends Record> Result<R> exactSelectFrom(
            DSLContext ctx, int nResults, org.jooq.Table<R> fn) {
        return exactSelectFrom(ctx, nResults, fn, null);
    }

    private static <R extends Record> Result<R> exactSelectFrom(
            DSLContext ctx, int nResults, org.jooq.Table<R> fn,
            java.util.function.IntSupplier rebindTimeoutMs) {
        return exactSelectFrom(ctx, nResults, fn, rebindTimeoutMs, false);
    }

    private static <R extends Record> Result<R> exactSelectFrom(
            DSLContext ctx, int nResults, org.jooq.Table<R> fn,
            java.util.function.IntSupplier rebindTimeoutMs, boolean rerunWhenShort) {
        return exactSelectFrom(ctx, nResults, fn, rebindTimeoutMs, rerunWhenShort, null, null);
    }

    private static <R extends Record> Result<R> exactSelectFrom(
            DSLContext ctx, int nResults, org.jooq.Table<R> fn,
            java.util.function.IntSupplier rebindTimeoutMs, boolean rerunWhenShort, String tenant, String collection) {
        return exactSelectFrom(ctx, nResults, fn, rebindTimeoutMs, rerunWhenShort, tenant, collection, null);
    }

    private static <R extends Record> Result<R> exactSelectFrom(
            DSLContext ctx, int nResults, org.jooq.Table<R> fn,
            java.util.function.IntSupplier rebindTimeoutMs, boolean rerunWhenShort, String tenant, String collection,
            java.util.function.IntUnaryOperator qualifyingUpTo) {
        return exactOnUnderReturn(ctx, nResults, () -> ctx.selectFrom(fn).fetch(), rebindTimeoutMs, rerunWhenShort,
                                  tenant, collection, qualifyingUpTo);
    }

    /** Count of exact re-runs of a short, non-empty page that carried a manifest predicate (nexus-6pfgb.61). */
    private static final java.util.concurrent.atomic.AtomicLong SHORT_PAGE_RERUNS =
            new java.util.concurrent.atomic.AtomicLong();

    /** Package-visible for tests, same shape as {@link #exactFallbackCount()}. */
    public static long shortPageRerunCount() {
        return SHORT_PAGE_RERUNS.get();
    }

    /**
     * Count of short pages NOT re-run because the manifest count showed the page already held every qualifying chunk
     * (nexus-8ptg4).
     */
    private static final java.util.concurrent.atomic.AtomicLong SHORT_PAGE_SKIPS =
            new java.util.concurrent.atomic.AtomicLong();

    /** Package-visible for tests, same shape as {@link #shortPageRerunCount()}. */
    public static long shortPageSkipCount() {
        return SHORT_PAGE_SKIPS.get();
    }

    /** Count of short-page exact re-runs that hit a fan-out arm's deadline and failed the arm (nexus-8ptg4). */
    private static final java.util.concurrent.atomic.AtomicLong SHORT_PAGE_RERUN_DEADLINES =
            new java.util.concurrent.atomic.AtomicLong();

    /** Package-visible for tests, same shape as {@link #shortPageRerunCount()}. */
    public static long shortPageRerunDeadlineCount() {
        return SHORT_PAGE_RERUN_DEADLINES.get();
    }

    /**
     * Count of short-page manifest counts (or their bound rebind) that hit a fan-out arm's deadline and failed the arm
     * (nexus-8ptg4); apart from {@link #shortPageRerunDeadlineCount()}, which counts the re-run's.
     */
    private static final java.util.concurrent.atomic.AtomicLong SHORT_PAGE_COUNT_DEADLINES =
            new java.util.concurrent.atomic.AtomicLong();

    /** Package-visible for tests, same shape as {@link #shortPageRerunCount()}. */
    public static long shortPageCountDeadlineCount() {
        return SHORT_PAGE_COUNT_DEADLINES.get();
    }

    /** Count of exact re-runs (nexus-bq06h): an absorption counter, so the belt is measurable. */
    private static final java.util.concurrent.atomic.AtomicLong EXACT_FALLBACKS =
            new java.util.concurrent.atomic.AtomicLong();

    /** Package-visible for tests, same shape as {@code DeadlockRetry.retryAttemptCount()}. */
    public static long exactFallbackCount() {
        return EXACT_FALLBACKS.get();
    }

    /**
     * RDR-191 Phase 4 (nexus-o8dil.16): thin wrapper over {@link DimTables#CHUNKS_TABLE_NAME}
     * rather than hand-rolling {@code "nexus.chunks_" + dim} — the raw-SQL table-name
     * channel {@link #upsertChunks} reads from must consult the same single name authority
     * {@link DimTables} gives the typed jOOQ channel, or the two channels drift
     * independently (DimTables' own class javadoc). {@code dim} is now vestigial for the
     * table name itself (every dim resolves to the SAME {@code nexus.chunks} table) but is
     * kept as a parameter: every call site already has a resolved {@code dim} in scope for
     * the embedding-column choice ({@link DimTables#embeddingColumn(int)}) right alongside
     * the table name, and dropping the parameter here would be a needless signature churn
     * for zero benefit. (nexus-zrcj7: {@link #searchWithTokens}/{@link #hybridSearch} no
     * longer call this — their reads now go through the generated
     * {@code plain_search_<dim>}/{@code text_gated_search_<dim>} function tables, vectors-
     * 009/010, whose own SQL body inlines the live_chunks/tombstone predicate directly.)
     */
    private static String chunksTable(int dim) {
        return DimTables.CHUNKS_TABLE_NAME;
    }

    /**
     * Typed-jOOQ live(c) condition for the get-family reads ({@link #get},
     * {@link #getWhere}, {@link #getEmbeddings}, {@link #getAllMetadata}, {@link #list}):
     * a chunk row is live iff it has at least one live owner in its OWN collection,
     * {@code EXISTS (SELECT 1 FROM nexus.chunk_live_owners(tenant, collection, chash))}
     * (RDR-192 Step 4, vectors-018; wired here by Step 5, nexus-wbfpw.10). The search
     * functions ({@code plain_search_<dim>}, {@code text_gated_search_*_<dim>},
     * {@code search_topic_scoped_<dim>}) and {@code nexus.live_chunks} call the same
     * function (vectors-019), so every read path shares one definition of liveness.
     *
     * <p>A chunk with no manifest row in its own collection is NOT live. The dead-set
     * form this replaces (nexus-msz9i, collection-scoped by GH #1546 / nexus-ky9ps)
     * hid a chunk only when an owning tombstoned row existed, so a manifest-less chunk
     * stayed visible (RDR-192 Gap 1).
     *
     * <p>{@code chunk_live_owners} is a set-returning {@code LANGUAGE sql STABLE
     * SECURITY INVOKER} function, so the planner inlines it into a semi-join with a
     * per-candidate index probe on {@code catalog_document_chunks}; its changeset
     * header carries the EXPLAIN evidence. The chash argument is the raw
     * {@code bytea} column, never its hex rendering, so the probe stays on the index.
     *
     * <p>{@code TombstoneFilterGateTest.scanTypedChunksSites} requires every named
     * get-family method to call this helper by name; keep the name.
     */
    /**
     * The RDR-225 partition-pruning scope of a collection's chunk rows: its embedding model, its tenant and
     * its name. {@code nexus.chunks} is LIST-partitioned by {@code embedding_model}, then by {@code tenant_id},
     * and the row-level-security policy is {@code current_setting}-based, so a statement that names only
     * {@code collection} plans against EVERY (model, tenant) leaf. A collection carries exactly one model (the
     * composite foreign key to {@code catalog_collections}), so this selects the same rows the bare
     * {@code collection = ?} did. The model comes from {@link CollectionRegistry#lookup} (cached in-process;
     * the first call on a miss opens its own transaction), so call it BEFORE {@code withTenant}, not inside it.
     */
    private org.jooq.Condition chunkScope(DimTables.ChunkTable ch, String tenant, String collection) {
        return chunkScope(ch, tenant,
            CollectionRegistry.lookup(tenantScope, tenant, collection).embeddingModel(), collection, gate3);
    }

    static org.jooq.Condition chunkScope(DimTables.ChunkTable ch, String tenant, String model,
                                         String collection) {
        return chunkScope(ch, tenant, model, collection, Gate3.never());
    }

    /**
     * {@link #chunkScope(DimTables.ChunkTable, String, String, String)} that selects the collection by id once {@code gate3}
     * holds (RDR-229 P3.5c, item 6): {@code collection_id = (SELECT collection_id FROM catalog_collections WHERE tenant_id = ? AND
     * name = ?)}, resolved by the same statement so the read pays no extra round trip. The partition scope (model and tenant) is
     * unchanged. A label that resolves to no id is no collection: the scope selects nothing.
     */
    static org.jooq.Condition chunkScope(DimTables.ChunkTable ch, String tenant, String model,
                                         String collection, Gate3 gate3) {
        return ch.embeddingModel().eq(model).and(ch.tenantId().eq(tenant))
            .and(IdOnly.collectionIs(tenant, ch.collectionId(), collection));
    }

    /**
     * {@code EXISTS} a live owner of the chunk row: {@code chunk_live_owners(tenant, collection, chash)} before gate 3, its
     * {@code chunk_live_owners_by_id(tenant, collection_id, chash)} twin from it (RDR-229 P3.5c; vectors-077-140). Both are
     * one-row SQL functions called in FROM so that they inline.
     */
    private static org.jooq.Condition liveChunksCondition(DSLContext ctx, DimTables.ChunkTable ch) {
        Field<byte[]> rawChash = ch.table().field("chash", byte[].class);
        // P4.0 stage B: id-only. The twin is called unconditionally: the boot floor serves no collection route before gate 3 latches.
        org.jooq.Table<?> owners = CHUNK_LIVE_OWNERS_BY_ID.call(ch.tenantId(), ch.collectionId(), rawChash);
        return DSL.exists(ctx.selectOne().from(owners));
    }

    /** Strip NUL (0x00) — unstorable in Postgres {@code text}/{@code jsonb} (nexus-rvfwj). */
    private static String stripNul(String s) {
        return (s != null && s.indexOf('\u0000') >= 0) ? s.replace("\u0000", "") : s;
    }

    /**
     * Recursively strip NULs from metadata string values (and keys). Postgres
     * {@code jsonb} rejects {@code NUL} escapes just as {@code text} rejects raw
     * NUL bytes, so metadata needs the same sanitization as chunk text.
     */
    @SuppressWarnings("unchecked")
    private static Map<String, Object> sanitizeNulDeep(Map<String, Object> meta) {
        if (meta == null) return null;
        return (Map<String, Object>) sanitizeNulValue(meta);
    }

    private static Object sanitizeNulValue(Object v) {
        if (v instanceof String s) {
            return stripNul(s);
        }
        if (v instanceof Map<?, ?> m) {
            Map<String, Object> out = new LinkedHashMap<>();
            for (Map.Entry<?, ?> e : m.entrySet()) {
                out.put(stripNul(String.valueOf(e.getKey())), sanitizeNulValue(e.getValue()));
            }
            return out;
        }
        if (v instanceof List<?> l) {
            List<Object> out = new ArrayList<>(l.size());
            for (Object o : l) {
                out.add(sanitizeNulValue(o));
            }
            return out;
        }
        return v;
    }

    /** pgvector cast-safe text literal: {@code [f1,f2,...]}. */
    private static String vectorLiteral(float[] vec) {
        StringBuilder sb = new StringBuilder(vec.length * 8 + 2).append('[');
        for (int i = 0; i < vec.length; i++) {
            if (i > 0) sb.append(',');
            sb.append(vec[i]);
        }
        return sb.append(']').toString();
    }

    /** {@code IN}-list placeholder string: {@code ?,?,...} (n >= 1). */
    private static String placeholders(int n) {
        if (n <= 0) {
            // "IN ()" is invalid SQL - every caller must guard the empty case first.
            throw new IllegalArgumentException("placeholders requires n >= 1, got " + n);
        }
        return String.join(",", java.util.Collections.nCopies(n, "?"));
    }

    /** RDR-180: hex-string binds against the bytea chash column. */
    private static String decodePlaceholders(int n) {
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < n; i++) {
            if (i > 0) sb.append(",");
            sb.append("decode(?, 'hex')");
        }
        return sb.toString();
    }

    /** NaN/Infinity cannot come from JSON parsing, but a programmatic caller
     * could pass them — rewrap so the handler's 400 ladder catches it, never
     * an unhandled NumberFormatException 500 (review c0e4493e finding 6). */
    private static java.math.BigDecimal toBigDecimalOperand(String operator, String key, Number n) {
        try {
            return new java.math.BigDecimal(n.toString());
        } catch (NumberFormatException e) {
            throw new IllegalArgumentException(
                operator + " for field '" + key + "' got a non-finite numeric operand: " + n);
        }
    }

    /**
     * nexus-6pfgb.41: a route (b) {@code where} split into the part the chunk row answers and the part the catalog
     * answers. {@code containment} is bound as {@code p_where} ({@code c.metadata @> p_where}); {@code manifest} is
     * bound as {@code p_manifest_where} / {@code p_manifest_path} and tested on the joined row's per-occurrence
     * object ({@code vectors-048}, the object {@code manifest_search_<dim>} builds).
     */
    record RouteBWhere(JSONB containment, ManifestPushdown.Plan manifest, boolean countable) {

        RouteBWhere(JSONB containment, ManifestPushdown.Plan manifest) {
            this(containment, manifest, true);
        }

        boolean hasManifest() {
            return manifest != null;
        }

        JSONB manifestContainment() {
            return manifest == null ? null : manifest.containment();
        }

        String manifestPath() {
            return manifest == null ? null : manifest.jsonPath();
        }
    }

    /**
     * Split a route (b) {@code where} (nexus-6pfgb.41, completed by nexus-qpt52). Every key {@link ManifestLabelStage}
     * answers leaves the containment and becomes the manifest plan, EXACTLY: {@link ManifestPushdown#ofExact} compiles
     * each predicate, a negative operator and a range on any answered key included, to the jsonpath that is true on an
     * occurrence's object when {@link ManifestLabelStage#testValue} is. Route (b) has no stage after the search that
     * could judge a key, which is why it cannot hand one off the way route (a) does; before nexus-qpt52 a key the SQL
     * did not compile (a negative operator, {@code indexed_at}, {@code bib_year}, {@code bib_venue}, {@code
     * bib_authors}, {@code bib_citation_count}) stayed in the containment, where it matched the last writer's chunk row
     * or, as an operator map, nothing at all. A key outside the answered set (a chunk-row key) stays in the
     * containment, as before.
     *
     * <p>{@code countable} is false when the bounded count of {@code manifest_qualifying_hits} could fall below the
     * rows the function returns: the count builds route (a)'s {@code content_type} array, which lists more words than
     * route (b)'s, so a negative operator on {@code content_type} admits fewer occurrences there than here (an
     * under-count would skip a re-run a starved page needs).
     *
     * <p>The split reads the where as route (a) does ({@link ManifestLabelStage#split}), so an operator the stage
     * refuses is refused here with the same {@link IllegalArgumentException}.
     */
    static RouteBWhere routeBWhere(Map<String, Object> where) {
        if (where == null || where.isEmpty()) {
            return new RouteBWhere(null, null);
        }
        var split = ManifestLabelStage.split(where);
        if (!split.active()) {
            return new RouteBWhere(JSONB.jsonb(toJson(where)), null);
        }
        ManifestPushdown.Plan plan = ManifestPushdown.ofExact(split.labels());
        Map<String, Object> rest = new LinkedHashMap<>();
        for (Map.Entry<String, Object> e : where.entrySet()) {
            if (!ManifestLabelStage.ANSWERED_KEYS.contains(e.getKey())) {
                rest.put(e.getKey(), e.getValue());
            }
        }
        return new RouteBWhere(rest.isEmpty() ? null : JSONB.jsonb(toJson(rest)), plan,
            !ManifestPushdown.negatesContentType(split.labels()));
    }

    /**
     * (containment, jsonpath) pair a Chroma-style metadata {@code where} map compiles
     * into for {@code nexus.plain_search_<dim>} (vectors-009) / {@code
     * nexus.text_gated_search_by_chash_<dim>}/{@code text_gated_search_hnsw_first_<dim>}
     * (vectors-011) — nexus-zrcj7 design of record (T2
     * nexus/decision-zrcj7-no-sql-strings-design-2026-09-03 [24207]), retiring
     * appendWherePredicate's raw-SQL-string translation. {@code containment} is bound
     * as the function's {@code p_where jsonb} argument ({@code metadata @> containment});
     * {@code jsonPath} is bound as the function's {@code p_where_path text} argument,
     * cast to {@code jsonpath} INSIDE the function body -- never SQL string
     * concatenation. Either or both may be {@code null} (no predicate of that kind).
     */
    record WherePlan(JSONB containment, String jsonPath, ManifestPushdown.Plan manifest, boolean excludeSensitive) {

        WherePlan(JSONB containment, String jsonPath) {
            this(containment, jsonPath, null, false);
        }

        WherePlan(JSONB containment, String jsonPath, ManifestPushdown.Plan manifest) {
            this(containment, jsonPath, manifest, false);
        }

        /**
         * This plan with the in-SQL manifest predicate (nexus-p89h4): when it is not null the search runs
         * through {@code manifest_search_<dim>}, which also tests an EXISTS on the catalog manifest.
         */
        WherePlan withManifest(ManifestPushdown.Plan manifestPlan) {
            return new WherePlan(containment, jsonPath, manifestPlan, excludeSensitive);
        }

        /**
         * This plan with {@code sensitivity=exclude} (nexus-rfvyy.7.3, RDR-243): every search function the plan
         * is passed to receives it as {@code p_exclude_sensitive}, so a chunk with a live sensitive owner is
         * dropped INSIDE the search predicate and the page is still filled to k from the rows that remain.
         */
        WherePlan withExcludeSensitive(boolean exclude) {
            return new WherePlan(containment, jsonPath, manifest, exclude);
        }
    }

    /**
     * Translate a Chroma-style metadata {@code where} map into a {@link WherePlan}
     * (nexus-zrcj7). Every other operator ({@code $ne}/{@code $in}/{@code $nin}/
     * {@code $gte}/{@code $lte}/{@code $gt}/{@code $lt}) compiles into ONE jsonpath
     * predicate-check fragment; all fragments are ANDed together (all-fields-ANDed,
     * same contract appendWherePredicate carries) and returned as a single
     * {@code jsonPath} string, bound as a VALUE -- this method never builds SQL text.
     *
     * <p><b>Tolerant-typing rule (T2 [24219] critique finding A, 2026-09-04):</b> the
     * retired appendWherePredicate always compared via {@code metadata->>'k'} (a TEXT
     * extraction), so a stored JSON number {@code 5} matched an operand {@code "5"} and
     * vice versa, and likewise for booleans -- {@code String.valueOf(operand)} was the
     * only typing the retired code ever did. JSONB containment and jsonpath's native
     * {@code ==} are both type-STRICT, so reproducing that tolerance requires routing
     * {@code $eq}/{@code $ne}/{@code $in}/{@code $nin} through a per-operand check:
     * <ul>
     *   <li>Operand is a plain scalar or {@code $eq}: if the operand is a
     *       {@code Number}, a {@code Boolean}, a numeric-looking {@code String}
     *       (parses as a {@link java.math.BigDecimal}), or the {@code String}
     *       {@code "true"}/{@code "false"} -- i.e. its {@code String.valueOf(...)}
     *       text COULD also equal a differently-JSON-typed stored value under the
     *       retired text compare -- emit a jsonpath OR of both literal forms, e.g.
     *       {@code ($."k" == 5 || $."k" == "5")}. Otherwise (a plain, non-numeric,
     *       non-boolean-looking string) containment stays exact: no JSON number's or
     *       boolean's text rendering can equal an arbitrary such string, so
     *       {@code metadata @> {"k": "v"}} is provably identical to the retired
     *       {@code metadata->>'k' = 'v'} for this one shape.</li>
     *   <li>{@code $ne}/{@code $in}/{@code $nin} apply the same per-operand dual-form
     *       rule (union of literal forms across every {@code $in}/{@code $nin} item)
     *       -- these operators never used containment even before this fix.</li>
     *   <li>Range operators ({@code $gte}/{@code $lte}/{@code $gt}/{@code $lt}) are
     *       UNCHANGED: they keep the retired split exactly -- numeric operand means a
     *       numeric jsonpath comparison (the old {@code jsonb_typeof} guard's
     *       equivalent under jsonpath's own native typing), string operand means a
     *       string comparison, with no cross-type tolerance in either the retired
     *       code or here.</li>
     * </ul>
     *
     * Null semantics (T2 [24207], typing note added [24219]):
     * <ul>
     *   <li>{@code $ne} -&gt; {@code (!exists($."k") || !(exists($."k" ? (@ == v))))} --
     *       an ABSENT key is KEPT, matching appendWherePredicate's
     *       {@code IS DISTINCT FROM} semantics. Every equality comparison is wrapped
     *       in its own {@code exists(path ? (@ == literal))} rather than a bare
     *       {@code path == literal} -- see {@link #existsEquals} for why a bare
     *       comparison silently breaks under jsonpath's three-valued logic once more
     *       than one literal form is ORed together.</li>
     *   <li>{@code $nin} -&gt; {@code (!exists($."k") || !(exists($."k" ? (@==a)) || ...))}.</li>
     *   <li>{@code $in} -&gt; {@code (exists($."k" ? (@==a)) || ...)}.</li>
     *   <li>A {@code null} operand always routes through the tolerant path with the
     *       SINGLE literal {@code "null"} (the retired code's own
     *       {@code String.valueOf(null)}) -- never containment, since
     *       {@code containment.put(key, null)} would mean "stored value IS json
     *       null", a different predicate than "stored value's text is the four-char
     *       string null".</li>
     * </ul>
     *
     * <p>Unsupported shapes fail loud with {@link IllegalArgumentException}, same
     * contract as appendWherePredicate, plus one new guard (T2 [24220] review
     * finding): a {@code $}-prefixed FIELD key (compound {@code $and}/{@code $or}),
     * an operator map with more than one operator, a non-list operand for
     * {@code $in}/{@code $nin}, a non-scalar (Map/List) operand for {@code $eq}/
     * {@code $ne}/{@code $in} item/{@code $nin} item -- unquoted nested JSON would
     * otherwise serialize straight into the jsonpath predicate text and fail as a
     * jsonpath SYNTAX error deep in Postgres, surfacing as an opaque 500 instead of
     * the 400 every other malformed {@code where} shape produces -- a non-numeric/
     * non-string operand for a range operator, or an unrecognized operator.
     */
    static WherePlan planWhere(Map<String, Object> where) {
        if (where == null || where.isEmpty()) {
            return new WherePlan(null, null);
        }
        Map<String, Object> containment = new LinkedHashMap<>();
        List<String> predicates = new ArrayList<>();
        for (Map.Entry<String, Object> e : where.entrySet()) {
            String key = e.getKey();
            Object value = e.getValue();
            if (key.startsWith("$")) {
                throw new IllegalArgumentException(
                    "compound where operator '" + key + "' is not supported on the vector "
                    + "bridge; express each field as its own predicate (all fields are ANDed)");
            }
            if (!(value instanceof Map<?, ?> ops)) {
                requireScalarOperand("$eq", key, value);
                addEquality(containment, predicates, jsonPathKey(key), key, value);
                continue;
            }
            if (ops.size() != 1) {
                throw new IllegalArgumentException(
                    "where operator map for field '" + key + "' must hold exactly one operator, got "
                    + ops.keySet());
            }
            Map.Entry<?, ?> op = ops.entrySet().iterator().next();
            String operator = String.valueOf(op.getKey());
            Object operand = op.getValue();
            String path = jsonPathKey(key);
            switch (operator) {
                case "$eq" -> {
                    requireScalarOperand(operator, key, operand);
                    addEquality(containment, predicates, path, key, operand);
                }
                case "$ne" -> {
                    requireScalarOperand(operator, key, operand);
                    List<String> literals = equalityLiterals(operator, key, operand);
                    predicates.add(
                        "(!exists(" + path + ") || !(" + orEqualsLiterals(path, literals) + "))");
                }
                case "$in" -> {
                    List<?> items = requireListOperand(operator, key, operand);
                    predicates.add(items.isEmpty() ? "(1 == 2)" : "(" + orEquals(path, items) + ")");
                }
                case "$nin" -> {
                    List<?> items = requireListOperand(operator, key, operand);
                    predicates.add(items.isEmpty()
                        ? "(1 == 1)"
                        : "(!exists(" + path + ") || !(" + orEquals(path, items) + "))");
                }
                case "$gte", "$lte", "$gt", "$lt" -> {
                    if (!(operand instanceof Number) && !(operand instanceof String)) {
                        throw new IllegalArgumentException(
                            operator + " for field '" + key + "' expects a numeric or string "
                            + "operand, got "
                            + (operand == null ? "null" : operand.getClass().getSimpleName()));
                    }
                    String cmp = switch (operator) {
                        case "$gte" -> ">=";
                        case "$lte" -> "<=";
                        case "$gt" -> ">";
                        default -> "<";
                    };
                    predicates.add(path + " " + cmp + " " + jsonPathLiteral(operator, key, operand));
                }
                default -> throw new IllegalArgumentException(
                    "unsupported where operator '" + operator + "' for field '" + key
                    + "'; supported: $eq, $ne, $in, $nin, $gte, $lte, $gt, $lt");
            }
        }
        JSONB containmentJsonb = containment.isEmpty() ? null : JSONB.jsonb(toJson(containment));
        String jsonPath = predicates.isEmpty() ? null : String.join(" && ", predicates);
        return new WherePlan(containmentJsonb, jsonPath);
    }

    /**
     * {@code $eq} (or plain-scalar shorthand) routing: containment when
     * {@code operand}'s text form is provably unambiguous against the retired
     * text-comparison semantics, a tolerant jsonpath OR otherwise (nexus-zrcj7,
     * T2 [24219] finding A).
     */
    private static void addEquality(
            Map<String, Object> containment, List<String> predicates, String path, String key, Object operand) {
        if (isTypeAmbiguousOperand(operand)) {
            predicates.add("(" + orEqualsLiterals(path, equalityLiterals("$eq", key, operand)) + ")");
        } else {
            containment.put(key, operand);
        }
    }

    /**
     * Reject a Map/List operand for {@code $eq}/{@code $ne}/{@code $in} item/
     * {@code $nin} item (T2 [24220] review finding): these serialize into raw,
     * unquoted JSON object/array text inside a jsonpath predicate string, which is
     * not valid jsonpath literal syntax and would otherwise surface as an opaque
     * Postgres jsonpath-syntax-error 500 instead of a 400. Range operators already
     * carry their own, tighter Number/String-only guard and need no separate call.
     */
    private static void requireScalarOperand(String operator, String key, Object operand) {
        if (operand instanceof Map || operand instanceof List) {
            throw new IllegalArgumentException(
                operator + " for field '" + key + "' expects a scalar operand (string, number, "
                + "boolean, or null), got " + operand.getClass().getSimpleName());
        }
    }

    /**
     * True when the retired appendWherePredicate's cross-type TEXT comparison
     * ({@code metadata->>key = String.valueOf(operand)}) could match a stored value
     * whose OWN JSON type differs from {@code operand}'s Java type -- i.e.
     * containment's type-preserving equality is NOT provably identical to the
     * retired semantics for this operand, and the caller must fall back to a
     * type-tolerant jsonpath OR instead (T2 [24219] finding A). A plain
     * non-numeric, non-boolean-looking String is the only operand shape where
     * containment stays exact.
     */
    private static boolean isTypeAmbiguousOperand(Object operand) {
        if (operand == null) {
            // Retired code compared against the literal 4-char string "null" via
            // String.valueOf(null); containment.put(key, null) would instead mean
            // "stored value IS json null" -- a different predicate entirely.
            return true;
        }
        if (operand instanceof Number || operand instanceof Boolean) {
            return true;
        }
        String text = String.valueOf(operand);
        return isNumericLooking(text) || "true".equals(text) || "false".equals(text);
    }

    private static boolean isNumericLooking(String s) {
        try {
            new java.math.BigDecimal(s);
            return true;
        } catch (NumberFormatException e) {
            return false;
        }
    }

    /**
     * All jsonpath equality-literal forms the retired TEXT comparison could match
     * for {@code operand}: one literal for a provably-unambiguous String, two
     * (typed form + string form) for anything the retired code's
     * {@code String.valueOf(...)} coercion could have matched across a
     * JSON-number/JSON-string or JSON-boolean/JSON-string boundary (T2 [24219]
     * finding A).
     */
    private static List<String> equalityLiterals(String operator, String key, Object operand) {
        String text = String.valueOf(operand); // matches appendWherePredicate's own coercion, incl. null -> "null"
        List<String> literals = new ArrayList<>(2);
        if (operand instanceof Number n) {
            literals.add(toBigDecimalOperand(operator, key, n).toPlainString());
            literals.add(jsonStringLiteral(text));
        } else if (operand instanceof Boolean b) {
            literals.add(b.toString());
            literals.add(jsonStringLiteral(text));
        } else if (operand == null) {
            // String form only: exists($.k) is false for a genuinely-absent key in
            // either semantics, and a stored JSON null's ->> text is SQL NULL, never
            // the string "null" -- so there is no separate JSON-null literal form
            // the retired text compare could ever have matched here.
            literals.add(jsonStringLiteral(text));
        } else if (isNumericLooking(text)) {
            literals.add(new java.math.BigDecimal(text).toPlainString());
            literals.add(jsonStringLiteral(text));
        } else if ("true".equals(text) || "false".equals(text)) {
            literals.add(text);
            literals.add(jsonStringLiteral(text));
        } else {
            literals.add(jsonStringLiteral(text));
        }
        return literals;
    }

    private static String jsonStringLiteral(String text) {
        try {
            return MAPPER.writeValueAsString(text);
        } catch (Exception e) {
            throw new IllegalArgumentException("where operand is not JSON-serializable: " + text, e);
        }
    }

    /**
     * A single equality check as an {@code exists(path ? (@ == literal))} filter,
     * rather than a bare {@code path == literal}. Required whenever more than one
     * literal form can be ORed together (T2 [24219] finding A's tolerant typing):
     * jsonpath comparison is three-valued (true/false/unknown) under its default lax
     * mode, and a TYPE-MISMATCHED {@code ==} yields {@code unknown}, not
     * {@code false} -- {@code unknown || false} stays {@code unknown} under
     * SQL/JSON's three-valued {@code ||}, and {@code metadata @@ jsonpath} demands a
     * definite {@code true} to match, treating {@code unknown} the same as
     * {@code false} (no match). A bare OR of mixed-type {@code ==} comparisons would
     * therefore silently fail to match the WELL-typed branch too, since the whole
     * OR collapses to {@code unknown} once ANY operand does. Wrapping each
     * comparison in its own {@code exists(...)} forces a definite boolean at that
     * boundary (a filter predicate that is {@code unknown} for an item excludes it,
     * so {@code exists()} on an empty result is a clean {@code false}) before the
     * surrounding {@code ||}/{@code !} ever see it -- confirmed by a live-Postgres
     * regression (a bare-OR encoding returned zero rows for a well-typed non-matching
     * comparison sharing a key with a type-mismatched one).
     */
    private static String existsEquals(String path, String literal) {
        return "exists(" + path + " ? (@ == " + literal + "))";
    }

    /** ORed {@code exists(...)} equality fragment over a pre-computed literal set, no parens. */
    private static String orEqualsLiterals(String path, List<String> literals) {
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < literals.size(); i++) {
            if (i > 0) sb.append(" || ");
            sb.append(existsEquals(path, literals.get(i)));
        }
        return sb.toString();
    }

    /**
     * ORed {@code exists(...)} equality fragment over {@code $in}/{@code $nin}
     * items, no parens: each item contributes its own tolerant literal set (T2
     * [24219] finding A), unioned with every other item's.
     */
    private static String orEquals(String path, List<?> items) {
        StringBuilder sb = new StringBuilder();
        boolean first = true;
        for (Object item : items) {
            requireScalarOperand("$in/$nin", "(list item)", item);
            for (String literal : equalityLiterals("$in/$nin", "(list item)", item)) {
                if (!first) sb.append(" || ");
                sb.append(existsEquals(path, literal));
                first = false;
            }
        }
        return sb.toString();
    }

    /** {@code $in}/{@code $nin} operand validation -- must be a List. */
    private static List<?> requireListOperand(String operator, String key, Object operand) {
        if (!(operand instanceof List<?> items)) {
            throw new IllegalArgumentException(
                operator + " for field '" + key + "' expects a list operand, got "
                + (operand == null ? "null" : operand.getClass().getSimpleName()));
        }
        return items;
    }

    /** Quoted jsonpath member accessor for an arbitrary metadata key: {@code $."key"}. */
    private static String jsonPathKey(String key) {
        try {
            return "$." + MAPPER.writeValueAsString(key);
        } catch (Exception e) {
            throw new IllegalArgumentException("where field key is not JSON-serializable: " + key, e);
        }
    }

    /**
     * A JSON-typed jsonpath scalar literal for {@code operand} -- numbers render as
     * plain numeric text (NaN/Infinity rejected the same way {@code toBigDecimalOperand}
     * already does), booleans as {@code true}/{@code false}, {@code null} as the
     * jsonpath {@code null} literal, and everything else (String, or any other
     * JSON-serializable scalar) via Jackson -- a JSON string literal is also valid
     * jsonpath string-literal syntax.
     */
    private static String jsonPathLiteral(String operator, String key, Object operand) {
        if (operand == null) {
            return "null";
        }
        if (operand instanceof Number n) {
            return toBigDecimalOperand(operator, key, n).toPlainString();
        }
        if (operand instanceof Boolean b) {
            return b.toString();
        }
        try {
            return MAPPER.writeValueAsString(operand);
        } catch (Exception e) {
            throw new IllegalArgumentException(
                operator + " for field '" + key + "' has a non-JSON-scalar operand: " + operand, e);
        }
    }

    /**
     * Typed jOOQ sibling of {@link #planWhere} (nexus-mzuj9, nexus-zrcj7): same Chroma
     * operator-subset ({@code $eq}/{@code $ne}/{@code $in}/{@code $nin}/{@code $gte}/
     * {@code $lte}/{@code $gt}/{@code $lt}, plain-scalar shorthand for {@code $eq}),
     * expressed as a {@link org.jooq.Condition} via jOOQ core's typed JSONB accessors
     * ({@link DSL#jsonbGetAttributeAsText}/{@link DSL#jsonbGetAttribute}, the same idiom
     * {@code CatalogRepository.DOC_META_DOC_ID} already uses) instead of a {@code
     * DSL.field}/{@code DSL.condition} raw-text template (nexus-zrcj7: retired the last
     * two, the {@code metadata ->> {0}} equality accessor and the range-operator {@code
     * cmp}-spliced comparison template flagged as a KNOWN RESIDUAL by this class's own
     * gate javadoc history). Used by the plain-equality {@link #getWhere}/
     * {@link #getAllMetadata} paths, which have no vector/trigram operator to entangle
     * with.
     *
     * @param metadataField the caller's typed {@code metadata} column ({@link
     *                       DimTables.ChunkTable#metadata()}) — the accessor no longer
     *                       relies on an unqualified {@code "metadata"} column name
     *                       resolving generically against whatever table happens to be
     *                       in the enclosing FROM clause.
     */
    static org.jooq.Condition metadataCondition(
            org.jooq.Field<JSONB> metadataField, String key, Object value) {
        if (key.startsWith("$")) {
            throw new IllegalArgumentException(
                "compound where operator '" + key + "' is not supported on the vector "
                + "bridge; express each field as its own predicate (all fields are ANDed)");
        }
        org.jooq.Field<String> mv = DSL.jsonbGetAttributeAsText(metadataField, key);
        if (!(value instanceof Map<?, ?> ops)) {
            return mv.eq(String.valueOf(value));
        }
        if (ops.size() != 1) {
            throw new IllegalArgumentException(
                "where operator map for field '" + key + "' must hold exactly one operator, got "
                + ops.keySet());
        }
        Map.Entry<?, ?> op = ops.entrySet().iterator().next();
        String operator = String.valueOf(op.getKey());
        Object operand = op.getValue();
        return switch (operator) {
            case "$eq" -> mv.eq(String.valueOf(operand));
            case "$ne" -> mv.isDistinctFrom(String.valueOf(operand));
            case "$in", "$nin" -> {
                if (!(operand instanceof List<?> items)) {
                    throw new IllegalArgumentException(
                        operator + " for field '" + key + "' expects a list operand, got "
                        + (operand == null ? "null" : operand.getClass().getSimpleName()));
                }
                if (items.isEmpty()) {
                    // $in [] matches nothing; $nin [] excludes nothing.
                    yield "$in".equals(operator) ? DSL.falseCondition() : DSL.trueCondition();
                }
                List<String> strItems = items.stream().map(String::valueOf).toList();
                yield "$in".equals(operator)
                    ? mv.in(strItems)
                    : mv.isNull().or(mv.notIn(strItems));
            }
            case "$gte", "$lte", "$gt", "$lt" -> {
                // nexus-4l80g: range operators, operand-typed (kept for the plain-
                // equality getWhere path; the vector-search where-translator moved to
                // planWhere's native jsonpath comparison, nexus-zrcj7). nexus-zrcj7
                // (this session): the numeric branch's "jsonb_typeof(...) = 'number'"
                // guard is now DSL.function("jsonb_typeof", ...) (the same bound-
                // PostgreSQL-function idiom TaxonomyRepository.advanceTopicsIdSequence
                // uses), ANDed with a typed numeric-cast comparison; the string branch
                // uses mv's own typed comparison methods directly. No operator text is
                // ever spliced into a string template.
                if (operand instanceof Number n) {
                    java.math.BigDecimal num = toBigDecimalOperand(operator, key, n);
                    org.jooq.Field<String> typeOf = DSL.function("jsonb_typeof", SQLDataType.VARCHAR,
                        DSL.jsonbGetAttribute(metadataField, key));
                    org.jooq.Field<java.math.BigDecimal> numeric = mv.cast(SQLDataType.NUMERIC);
                    org.jooq.Condition typeCond = typeOf.eq(DSL.inline("number"));
                    org.jooq.Condition cmpCond = switch (operator) {
                        case "$gte" -> numeric.greaterOrEqual(num);
                        case "$lte" -> numeric.lessOrEqual(num);
                        case "$gt"  -> numeric.greaterThan(num);
                        default     -> numeric.lessThan(num);
                    };
                    yield typeCond.and(cmpCond);
                } else if (operand instanceof String str) {
                    yield switch (operator) {
                        case "$gte" -> mv.greaterOrEqual(str);
                        case "$lte" -> mv.lessOrEqual(str);
                        case "$gt"  -> mv.greaterThan(str);
                        default     -> mv.lessThan(str);
                    };
                } else {
                    throw new IllegalArgumentException(
                        operator + " for field '" + key + "' expects a numeric or string "
                        + "operand, got "
                        + (operand == null ? "null" : operand.getClass().getSimpleName()));
                }
            }
            default -> throw new IllegalArgumentException(
                "unsupported where operator '" + operator + "' for field '" + key
                + "'; supported: $eq, $ne, $in, $nin, $gte, $lte, $gt, $lt");
        };
    }

    private static String toJson(Map<String, Object> metadata) {
        Map<String, Object> m = metadata != null ? metadata : Map.of();
        try {
            return MAPPER.writeValueAsString(m);
        } catch (Exception e) {
            throw new IllegalArgumentException("metadata is not JSON-serializable: " + m, e);
        }
    }

    // ── RDR-169 G5: address-triple enrichment (chash / source_uri / span) ────────

    /**
     * The manifest owner of each (collection, chash) a result window names, in one batched lookup per
     * collection (RDR-169 G5, bead nexus-jkv85; reshaped by nexus-6pfgb.26, RDR-236 Phase 3).
     *
     * <p>A chash held by several documents has several {@code catalog_document_chunks} rows. The row's
     * {@code source_uri} and its span ({@code line_start}, {@code line_end}, {@code chunk_start_char},
     * {@code chunk_end_char}) must come from ONE of them, the same one every time: the owner INSIDE the
     * searched collection with the lowest {@code doc_id}, then the lowest position, over documents that are
     * not tombstoned (nexus-mqd6t). It replaces a tenant-wide join folded into a map where the last row won,
     * so a document in another collection, or whichever row the planner emitted last, could name the row's
     * {@code source_uri} while the span came from the shared chunk row's last writer. A chash with no live
     * manifest row has no entry: the caller keeps the chunk row's own values and a null {@code source_uri}.
     *
     * <p>Runs under the tenant's RLS, chunked at {@link #SOURCE_URI_JOIN_BATCH} chashes per statement (the
     * stage's {@code LOOKUP_BATCH}), joined to {@code catalog_documents} with an explicit tenant bind as
     * defence in depth (fix #H2).
     *
     * @param tenant               the tenant whose catalog rows to query (RLS-scoped)
     * @param chashesByCollection  the 64-hex chashes of the window, by the collection they were read from
     * @param markShared           true when the caller reads the owner's SPAN (a search row): one more
     *                             statement then asks which owners' chunks another document holds
     *                             ({@link ManifestLabelStage#firstOwners}); false for a caller that reads only
     *                             the {@code source_uri} (the get-envelope), which runs no such statement
     * @return owner per {@link ManifestLabelStage#ownerKey}
     */
    private Map<String, ManifestLabelStage.Occurrence> ownersByChash(
            String tenant, Map<String, Set<String>> chashesByCollection, boolean markShared) {
        ownerLookupCalls.incrementAndGet();
        if (chashesByCollection.isEmpty()) return Map.of();
        return labelStage().firstOwners(tenant, chashesByCollection, markShared);
    }

    /** Precompiled hex pattern for chunk_text_hash validation (fix #M1-cr: length+charset). */
    static final Pattern HEX64 = Pattern.compile("[0-9a-f]{64}");

    // nexus-lgdel.l1: HEX32 / isLegacyHex32 (the auto-converge-window 32-hex
    // admission predicate) are RETIRED WITH nexus.chash_alias — the window
    // this tolerated (cohort engine booted, chash-rekey rung not yet run)
    // cannot occur once the rung and RekeyOps are both deleted. See
    // enrichSearchRows below for the tightened guard.

    /**
     * Compute a span string from chunk metadata (RDR-169 G5, bead nexus-jkv85).
     *
     * <p>Span priority (highest-fidelity first):
     * <ol>
     *   <li>{@code chash:<chunk_text_hash>} — full 64-char lowercase-hex sha256 from stored
     *       metadata (matches the {@code _SPAN_PATTERN} {@code chash:} form used by catalog
     *       links). A non-hex 64-char value falls through to the next priority rather than
     *       emitting a malformed span.
     *   <li>{@code line_start-line_end} — line range when both fields are present and
     *       {@code line_end > 0}.
     *   <li>{@code ""} — whole-document span when no positional data is available.
     * </ol>
     *
     * @param meta the chunk's metadata map (already deserialized from JSONB)
     * @return span string matching the Python {@code _SPAN_PATTERN}; never null
     */
    static String spanFromMeta(Map<String, Object> meta) {
        // Priority 1: chash:<full_sha256> from chunk_text_hash metadata field.
        // Length AND hex-charset check: a 64-char non-hex value must not emit a malformed span.
        Object cth = meta.get("chunk_text_hash");
        if (cth instanceof String s && HEX64.matcher(s).matches()) {
            return "chash:" + s;
        }
        // Priority 2: line_start-line_end (both must be present; line_end > 0 = positioned)
        Object ls = meta.get("line_start");
        Object le = meta.get("line_end");
        if (ls instanceof Number lsn && le instanceof Number len) {
            int lineEnd = len.intValue();
            if (lineEnd > 0) {
                return lsn.intValue() + "-" + lineEnd;
            }
        }
        // Fallback: whole-document (empty span)
        return "";
    }

    /**
     * Enrich CHUNK-LEVEL search result rows with the address triple (RDR-169 G5, bead nexus-jkv85).
     *
     * <p><strong>Chunk-level callers only.</strong> {@code row.get("id")} IS the chash — this
     * is the invariant for {@link #searchWithTokens} and {@link #hybridSearchWithTokens} rows.
     * Document-level paths ({@code searchMetadataScoped}, {@code searchGraphHop}) return tumblers
     * as id and MUST NOT call this method.
     *
     * <p>Always adds {@code chash} and {@code span} to each row in-place (free — no I/O).
     * Adds {@code source_uri} only when {@code includeSourceUri} is {@code true} (opt-in,
     * default false).
     *
     * <p>nexus-6pfgb.26: every row also names its manifest owner, from ONE lookup per window ({@link
     * #ownersByChash}) whether or not {@code source_uri} was asked for: {@code doc_id} and {@code position}
     * of the owner's first live manifest row in the row's own collection, and that row's span ({@code
     * line_start}, {@code line_end}, {@code chunk_start_char}, {@code chunk_end_char}) where the manifest
     * has a value, and for a NULL field the same rule as the expanded path below ({@link
     * ManifestLabelStage#putSpan}), so the document, the file and the lines on a citation are one owner's.
     * A former holder leaves no manifest trace, so the write side clears the chunk row's field when the
     * sole holder left lacks it ({@code DepartedWriterSpans}); the cases it does not reach are listed on
     * putSpan. A chunk with no
     * live owner keeps its own span and gets neither key.
     *
     * <p>{@code labelStageFollows}: a {@link ManifestLabelStage} pass will expand each row to its owning
     * documents, and writes each copy's own {@code doc_id}, {@code position}, {@code source_uri} and span,
     * falling back, for a NULL manifest field, to the CHUNK ROW's value when no other document holds the
     * chunk and to no value when one does, tombstoned or not (nexus-pvkbv,
     * {@link ManifestLabelStage#putSpan}). This method then runs NO owner lookup and leaves those fields as
     * the chunk row has them (a null {@code source_uri} when asked for), or an owner without a recorded span
     * would inherit the first owner's.
     *
     * <p>Field-presence contract:
     * <ul>
     *   <li>{@code includeSourceUri=false}: {@code source_uri} is ABSENT from each row
     *       (byte-identical wire shape to callers that never set the flag).
     *   <li>{@code includeSourceUri=true}: {@code source_uri} present; value is the URI
     *       string when a catalog row exists, {@code null} when not.
     * </ul>
     *
     * @param tenant           the tenant for the catalog JOIN (RLS-scoped)
     * @param rows             the chunk-level search result rows to enrich (mutated in-place)
     * @param includeSourceUri when true, resolves source_uri via a catalog JOIN
     * @param labelStageFollows true when a label or document-key filter's stage runs over these rows next
     * @param excludeSensitive  true when the request asked for {@code sensitivity=exclude}: a row the sensitive lookup
     *                          then flags is dropped from {@code rows} ({@link #attachSensitive})
     * @return the {@code (collection, id)} keys of the rows that drop removed, for a caller that reports ids it served
     */
    private List<String> enrichSearchRows(String tenant, List<Map<String, Object>> rows,
                                          boolean includeSourceUri, boolean labelStageFollows,
                                          boolean excludeSensitive) {
        if (rows.isEmpty()) return List.of();
        // nexus-6pfgb.26: ONE lookup per window, whether or not source_uri was asked for: the owner's
        // doc_id, position and span come from the same row, so every chunk-level row needs it. Under a
        // label or document-key filter none: the stage that runs next re-points source_uri, doc_id,
        // position and span on every row that has an owner (ManifestLabelStage#expanded) from its own
        // lookup, and a row with no owner keeps the chunk row's values and a null source_uri either way.
        Map<String, ManifestLabelStage.Occurrence> owners = Map.of();
        if (!labelStageFollows) {
            Map<String, Set<String>> chashesByCollection = new LinkedHashMap<>();
            for (Map<String, Object> row : rows) {
                if (row.get("id") instanceof String s && HEX64.matcher(s).matches()
                        && row.get("collection") instanceof String c) {
                    chashesByCollection.computeIfAbsent(c, k -> new LinkedHashSet<>()).add(s);
                }
            }
            owners = ownersByChash(tenant, chashesByCollection, true);
        }
        for (Map<String, Object> row : rows) {
            Object idVal = row.get("id");
            // Fail loud if id is not chash-shaped (RDR-180) — document-level
            // callers (tumbler ids) must not reach here. The nexus-p78a0
            // auto-converge-window tolerance for legacy 16-byte-key rows
            // (cohort engine booted, chash-rekey rung not yet run) is
            // RETIRED at nexus-lgdel.l1 along with the rung and RekeyOps:
            // that window cannot occur once nothing ever writes a
            // legacy-width row and nothing rekeys one, so a 64-only guard
            // no longer risks 422ing a live store — a shorter id here is
            // now genuine corruption, not an expected transient shape.
            if (!(idVal instanceof String chashStr) || chashStr.length() != 64) {
                throw new IllegalStateException(
                    "enrichSearchRows: id '" + idVal + "' is not a 64-hex chash "
                    + "— only chunk-level search rows may be enriched");
            }
            row.put("chash", chashStr);
            Object coll = row.get("collection");
            ManifestLabelStage.Occurrence owner = coll instanceof String c
                ? owners.get(ManifestLabelStage.ownerKey(c, chashStr)) : null;
            if (owner != null) {
                // The row names its owner, and that owner's span replaces the shared chunk row's (the last
                // writer's); a NULL manifest field keeps the row's value (a legacy manifest row) unless another
                // document holds the chunk, when it is dropped (nexus-pvkbv, ManifestLabelStage#putSpan).
                row.put("doc_id", owner.docId());
                row.put("position", owner.position());
                ManifestLabelStage.putSpan(row, owner);
            }
            // spanFromMeta reads chunk_text_hash / line_start / line_end from the FLATTENED row (search rows
            // include metadata keys at the top level, via row.putAll(fromJson(...))). It runs AFTER the
            // owner's span lands: the chash form is text-determined, and the line form, its fallback for a
            // row with no chunk_text_hash, then names the owner's lines, not the last writer's.
            row.put("span", spanFromMeta(row));
            if (includeSourceUri) {
                // Under a label filter owners is empty and the stage overwrites this null with the
                // expanded row's own document URI; the key exists for it to do so.
                row.put("source_uri", owner != null ? owner.sourceUri() : null);
            }
        }
        return attachSensitive(tenant, rows, excludeSensitive);
    }

    /**
     * Put {@code sensitive} on every hit (nexus-rfvyy.7.3, RDR-243): true when ANY LIVE owner of the hit's chunk is
     * sensitive, whether or not the request asked for the exclusion. One {@code nexus.chunk_sensitive_many} call per
     * collection the page holds, over that collection's result chashes, in one tenant-scoped transaction after the
     * search; a row carries the chunk's chash as {@code chash} (document-level rows, whose {@code id} is a tumbler) or
     * as its {@code id}. A lookup that fails fails the search: a hit is never served with its flag unknown.
     */
    private List<String> attachSensitive(String tenant, List<Map<String, Object>> rows, boolean excludeSensitive) {
        if (rows.isEmpty()) return List.of();
        Map<String, Set<String>> chashesByCollection = new LinkedHashMap<>();
        for (Map<String, Object> row : rows) {
            Object chash = row.get("chash") instanceof String c ? c : row.get("id");
            if (!(chash instanceof String hex) || !HEX64.matcher(hex).matches()
                    || !(row.get("collection") instanceof String coll)) {
                throw new IllegalStateException(
                    "attachSensitive: a search row names no chunk (chash " + chash + ", collection "
                    + row.get("collection") + ")");
            }
            chashesByCollection.computeIfAbsent(coll, k -> new LinkedHashSet<>()).add(hex);
        }
        runBeforeSensitiveLookupHook();
        Set<String> sensitiveKeys = tenantScope.withTenant(tenant, ctx -> {
            Set<String> out = new HashSet<>();
            for (var e : chashesByCollection.entrySet()) {
                for (String hex : ChunkSensitivity.sensitiveChashes(ctx, tenant, e.getKey(), e.getValue())) {
                    out.add(ManifestLabelStage.ownerKey(e.getKey(), hex));
                }
            }
            return out;
        });
        for (Map<String, Object> row : rows) {
            String hex = row.get("chash") instanceof String c ? c : (String) row.get("id");
            row.put("sensitive", sensitiveKeys.contains(ManifestLabelStage.ownerKey((String) row.get("collection"), hex)));
        }
        return excludeSensitive ? dropSensitiveRows(rows) : List.of();
    }

    /**
     * Drop the rows flagged {@code sensitive}. The search ran in one transaction and the flag lookup runs in another,
     * so a document flagged in between yields a row the search admitted that the lookup then reports sensitive; under
     * {@code sensitivity=exclude} such a row must not be served (review fix F2, nexus-rfvyy.7.4). A flag lookup never
     * adds a row, so the page can only come back shorter than the search made it, never wrong.
     */
    private static List<String> dropSensitiveRows(List<Map<String, Object>> rows) {
        if (rows.isEmpty()) return List.of();
        List<String> dropped = new ArrayList<>();
        rows.removeIf(r -> {
            if (!Boolean.TRUE.equals(r.get("sensitive"))) return false;
            dropped.add(rowKey(String.valueOf(r.get("collection")), String.valueOf(r.get("id"))));
            return true;
        });
        return dropped;
    }

    private static String rowKey(String collection, String id) {
        return collection + "\u0000" + id;
    }

    /**
     * Take the ids the race drop removed out of each collection's lexical report (nexus-rfvyy.7.17): a
     * {@link LexicalStat#ids()} entry is documented as "in the response", and the id of a row dropped after the
     * search is not. The count falls with the ids; both stay as the statement returned them when nothing was dropped.
     * Keyed by (collection, id), because one chash can be a hit in two collections and be flagged in only one.
     */
    private static List<LexicalStat> withoutRacedIds(List<PerCollectionStat> stats, List<LexicalStat> lexicalStats,
                                                     Set<String> raced) {
        List<LexicalStat> out = new ArrayList<>(lexicalStats.size());
        for (int i = 0; i < lexicalStats.size(); i++) {
            LexicalStat st = lexicalStats.get(i);
            String collection = stats.get(i).collection();
            List<String> kept = st.ids().stream().filter(id -> !raced.contains(rowKey(collection, id))).toList();
            int removed = st.ids().size() - kept.size();
            out.add(removed == 0 ? st
                : new LexicalStat(Math.max(0, st.count() - removed), kept, st.error(), st.errorKind()));
        }
        return out;
    }

    /**
     * Test seam (review fix F2): runs between the search or read and the sensitive-flag lookup, the window in which a
     * document can be flagged. Null in production.
     */
    private static volatile Runnable beforeSensitiveLookupHookForTests;

    /** Install (or, with null, clear) the {@link #beforeSensitiveLookupHookForTests}; for tests only. */
    public static void setBeforeSensitiveLookupHookForTests(Runnable hook) {
        beforeSensitiveLookupHookForTests = hook;
    }

    /** Run the seam if a test installed one; the catalog by-address reads call it too (CatalogRepository). */
    public static void runBeforeSensitiveLookupHook() {
        Runnable h = beforeSensitiveLookupHookForTests;
        if (h != null) h.run();
    }

    /**
     * Enrich a {@code {ids, documents, metadatas}} get-envelope with address triple parallel
     * lists (RDR-169 G5, bead nexus-jkv85).
     *
     * <p>Always adds {@code chashes} and {@code spans} as parallel lists aligned with
     * {@code ids}. The existing three keys are UNTOUCHED. Adds {@code source_uris} only when
     * {@code includeSourceUri} is {@code true} (gates the catalog JOIN).
     *
     * <p>Field-presence contract:
     * <ul>
     *   <li>{@code includeSourceUri=false}: {@code source_uris} is ABSENT from the envelope.
     *   <li>{@code includeSourceUri=true}: {@code source_uris} present and parallel with ids;
     *       null entries where no catalog row exists.
     * </ul>
     *
     * @param tenant           the tenant for the catalog JOIN (RLS-scoped)
     * @param envelope         the raw get envelope (must contain {@code ids} and {@code metadatas})
     * @param includeSourceUri when true, resolves source_uris via a catalog JOIN
     * @return a new map containing all existing keys plus the new parallel lists
     */
    @SuppressWarnings("unchecked")
    private Map<String, Object> enrichGetEnvelope(String tenant, String collection,
                                                   Map<String, Object> envelope, boolean includeSourceUri) {
        Object idsRaw = envelope.get("ids");
        if (!(idsRaw instanceof List<?>)) return envelope;
        List<String> ids = (List<String>) idsRaw;
        if (ids.isEmpty()) return envelope;

        // Defensive cast: bail gracefully if metadatas is not the expected shape
        Object metasRaw = envelope.get("metadatas");
        List<Map<String, Object>> metas = (metasRaw instanceof List<?>) ? (List<Map<String, Object>>) metasRaw : null;

        // nexus-6pfgb.26: the same collection-scoped, deterministic owner as a search row's source_uri.
        // The span lists stay the chunk rows' own: this envelope returns the rows' metadata as stored.
        Map<String, ManifestLabelStage.Occurrence> owners = Map.of();
        if (includeSourceUri) {
            Set<String> hexes = new LinkedHashSet<>();
            for (String id : ids) {
                if (id != null && HEX64.matcher(id).matches()) hexes.add(id);
            }
            owners = ownersByChash(tenant, hexes.isEmpty() ? Map.of() : Map.of(collection, hexes), false);
        }

        List<String> chashes   = new ArrayList<>(ids.size());
        List<String> sourceUris = includeSourceUri ? new ArrayList<>(ids.size()) : null;
        List<String> spans     = new ArrayList<>(ids.size());

        for (int i = 0; i < ids.size(); i++) {
            String chash = ids.get(i);
            chashes.add(chash);
            if (includeSourceUri) {
                ManifestLabelStage.Occurrence owner = chash != null
                    ? owners.get(ManifestLabelStage.ownerKey(collection, chash)) : null;
                sourceUris.add(owner != null ? owner.sourceUri() : null);
            }
            Map<String, Object> meta = (metas != null && i < metas.size()) ? metas.get(i) : Map.of();
            spans.add(spanFromMeta(meta != null ? meta : Map.of()));
        }

        Map<String, Object> out = new LinkedHashMap<>(envelope);
        out.put("chashes", chashes);
        if (includeSourceUri) {
            out.put("source_uris", sourceUris);
        }
        out.put("spans", spans);
        return out;
    }

    // ── JSON / SQL helpers ────────────────────────────────────────────────────

    static Map<String, Object> fromJson(String json) {
        if (json == null || json.isBlank()) return Map.of();
        try {
            return MAPPER.readValue(json, MAP_TYPE);
        } catch (Exception e) {
            throw new IllegalStateException("stored metadata is not valid JSON: " + json, e);
        }
    }

    private static final TypeReference<List<Map<String, Object>>> LIST_TYPE = new TypeReference<>() {};

    /** RDR-191: parses {@code gc_quarantine_orphans}'s capped {@code sample} column. */
    private static List<Map<String, Object>> fromJsonList(String json) {
        if (json == null || json.isBlank()) return List.of();
        try {
            return MAPPER.readValue(json, LIST_TYPE);
        } catch (Exception e) {
            throw new IllegalStateException("stored sample is not valid JSON array: " + json, e);
        }
    }
}
