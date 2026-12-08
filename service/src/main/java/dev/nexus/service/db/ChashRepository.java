package dev.nexus.service.db;

import dev.nexus.service.datamove.Gate3;
import dev.nexus.service.vectors.DimTables;
import org.jooq.DSLContext;
import org.jooq.Field;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;

import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * RDR-187 (bead nexus-piwya.3) — the chash lookup surface, served from the
 * chunks tables.
 *
 * <p>Until RDR-187 this class fronted {@code nexus.chash_index}, the router
 * remnant of the split-store architecture: a dual-written copy of "which
 * collections hold this chash" that leaked orphans on every deletion path
 * (292,230 rows dangling in production). The chunks tables
 * ({@code chunks_384/768/1024}) ARE the chash-keyed store — the PK is
 * {@code (tenant_id, collection, chash)} — so every question the router
 * answered is answered here by probing them directly, using the
 * {@code idx_chunks_<dim>_tenant_chash} indexes (nexus-piwya.1).
 *
 * <p>Conformance contract (pinned by {@code ChashRerouteConformanceTest}):
 * answers are a SUPERSET of the router's — exact agreement on every router
 * row backed by a real chunk, plus resolution of RDR-169 reference-only
 * chunks the router never knew. Router rows without a backing chunk (the
 * orphan class) are correctly NOT resolved. {@code created_at} carries the
 * identical "when this chash entered this collection" semantics
 * (first-insert-per-key; both chunk upsert paths exclude it from their
 * ON CONFLICT set-lists — RDR-187 research finding 1).
 *
 * <p>WRITES ARE GONE: the router was the only thing written. The chunks
 * tables are written by the vector ingest paths ({@code PgVectorRepository});
 * {@code ChashHandler} answers the old write shapes with 410 Gone (the
 * one-release deprecated-no-op mixed-version window, RDR-187 finding 3,
 * closed at nexus-piwya.11; {@code delete_collection} joined the 410 group
 * separately at nexus-lgdel.l2, an orphan with zero callers). The exception:
 * {@link #renameCollection} stays REAL (rerouted to re-home
 * {@code chunks_<dim>.collection}; idempotent when the RDR-164 catalog
 * cascade already did the work). {@code resolveLegacyRef}, which read the
 * {@code chash_alias} legacy-reference map, was DELETED at nexus-lgdel.l1 —
 * the map's beneficiary population reached zero and the table is dropped.
 *
 * <p>All methods route through {@link TenantScope#withTenant} so every row
 * access is stamped with the tenant GUC and enforced by RLS.
 */
public final class ChashRepository {

    /**
     * UTC second-precision ISO-8601 formatter matching Python's
     * {@code datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}.
     */
    public static final DateTimeFormatter UTC_SECOND =
            DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss'Z'")
                             .withZone(ZoneOffset.UTC);

    private final TenantScope tenantScope;
    private final Gate3 gate3;
    /** RDR-229 P3.5a: the rename refusal this repository's rename consults first ({@link RenameGuard#open()} never refuses). */
    private final RenameGuard renameGuard;

    public ChashRepository(TenantScope tenantScope) {
        this(tenantScope, Gate3.never(), RenameGuard.open());
    }

    /** The rename guard alone: gate 3 never holds (P3.5a's callers and tests). */
    public ChashRepository(TenantScope tenantScope, RenameGuard renameGuard) {
        this(tenantScope, Gate3.never(), renameGuard);
    }

    /** RDR-229 P3.5c: from gate 3 on the install the readers name a collection by its id column ({@link CollectionKey}). */
    public ChashRepository(TenantScope tenantScope, Gate3 gate3) {
        this(tenantScope, gate3, RenameGuard.open());
    }

    /** The production constructor: the one gate-3 signal and the one rename guard ({@code NexusService} passes both). */
    public ChashRepository(TenantScope tenantScope, Gate3 gate3, RenameGuard renameGuard) {
        this.tenantScope = tenantScope;
        this.gate3 = java.util.Objects.requireNonNull(gate3, "gate3");
        this.renameGuard = java.util.Objects.requireNonNull(renameGuard, "renameGuard");
    }

    // ── legacy-reference resolution: RETIRED at nexus-lgdel.l1 ────────────────
    // resolveLegacyRef read the permanent nexus.chash_alias map (RDR-180
    // Item3 read seam, nexus-jxizy.6). The table is DROPPED — its
    // beneficiary population reached zero (Hal directive 2026-08-16, T2
    // nexus/plan-legacy-retirement-2026-08-16). See git history for the
    // deleted implementation.

    // ── lookup ─────────────────────────────────────────────────────────────────

    /**
     * The lookup probe, typed: the collections holding this chash as the registry's current label of each chunk's
     * {@code collection_id}, joined on the id. Public so {@code ChashProbePlanShapeTest} EXPLAINs exactly the statement {@code lookup} runs.
     */
    public static org.jooq.ResultQuery<?> idProbe(DSLContext ctx, String tenant, byte[] chash) {
        return ctx.select(CATALOG_COLLECTIONS.NAME.as("collection"), CHUNKS.CREATED_AT)
            .from(CHUNKS).join(CATALOG_COLLECTIONS)
            .on(CATALOG_COLLECTIONS.TENANT_ID.eq(CHUNKS.TENANT_ID)
                .and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(CHUNKS.COLLECTION_ID)))
            .where(CHUNKS.TENANT_ID.eq(tenant).and(CHUNKS.CHASH.eq(chash)));
    }

    /**
     * Return all {@code (collection, created_at)} rows for {@code chash} —
     * the collections whose chunk store actually holds this content.
     *
     * <p>Returns an empty list when {@code chash} is unknown. Response keys
     * ({@code collection}, {@code created_at}) and the second-precision UTC
     * timestamp format are unchanged from the router era — the HTTP shape is
     * part of the RDR-187 compatibility contract.
     *
     * <p>RDR-229 P4.0 stage B: the collection is the registry's label of the chunk's id, joined on the id; the chunk's own name column
     * is not read (P4.1 drops it), and {@code ChashProbePlanShapeTest} EXPLAINs {@link #idProbe}, the statement this runs.
     */
    public List<Map<String, String>> lookup(String tenant, Chash chash) {
        byte[] bytes = chash.toBytes();
        return tenantScope.withTenant(tenant, ctx -> {
            var rows = idProbe(ctx, tenant, bytes).fetch();
            List<Map<String, String>> result = new ArrayList<>(rows.size());
            for (var r : rows) {
                OffsetDateTime ts = r.get("created_at", OffsetDateTime.class);
                String tsStr = ts != null ? UTC_SECOND.format(ts.atZoneSameInstant(ZoneOffset.UTC)) : "";
                result.add(Map.of("collection", r.get("collection", String.class), "created_at", tsStr));
            }
            return result;
        });
    }

    // ── distinct_collections ───────────────────────────────────────────────────

    /**
     * Return every distinct collection holding at least one chunk for this
     * tenant.
     *
     * <p>Used by {@code nx catalog chash-reconcile} to identify ghost
     * collections. Chunk-backed truth: registry stubs with zero chunks do
     * not appear (matching the router's behavior, which only knew
     * collections that had received rows).
     *
     * <p>RDR-191 Phase 4 (lane D5, bead nexus-o8dil.48 part 2): was a
     * three-iteration loop over {@code DimTables.CHUNKS} — since every dim
     * key now resolves to the SAME unified table instance, looping added
     * nothing but two redundant round trips (the {@code Set} absorbed the
     * duplicates silently); collapsed to one query. Any dim key works as
     * the representative accessor since {@code .table()}/{@code
     * .collection()}/{@code .tenantId()} are identical across dims.
     */
    public Set<String> distinctCollections(String tenant) {
        DimTables.ChunkTable ch = DimTables.CHUNKS.get(384);
        return tenantScope.withTenant(tenant, ctx ->
            // DISTINCT collection_id first, then each id's label once (not a correlated label per chunk row); a chunk row's id always has
            // its registry row (the chunk's foreign key), so the join drops nothing
            new HashSet<>(CollectionKey.distinctLabels(ctx, tenant, ch.table(), ch.tenantId().eq(tenant), CHUNKS.COLLECTION_ID)));
    }

    // ── rename_collection ──────────────────────────────────────────────────────

    /**
     * The chunk re-home verb of a collection rename. The name path is retired (RDR-229 P4.0 stage B): the verb refuses before
     * gate 3 has latched ({@link RenameRefusedException}, through {@link RenameGuard#runRename}) and, once it has, is a no-op that
     * answers 0, after checking that the registry rename already moved the label ({@code rename_not_in_registry} otherwise). The
     * catalog's one-row rename re-homes the chunks, the manifest and the registry in one transaction by id, so there is nothing
     * left for this verb to move. The label rule, the quarantine refusal and the arguments' shape are judged before any of that.
     */
    public int renameCollection(String tenant, String oldCollection, String newCollection) {
        if (oldCollection == null || oldCollection.isBlank()
                || newCollection == null || newCollection.isBlank()) {
            throw new IllegalArgumentException("old and new collection must not be empty");
        }
        // The target is a label a user supplied: judged by the label rule the catalog rename applies (n3hhc's class).
        CollectionLabel.validateUserLabel(newCollection);
        // nexus-wbfpw.71: a re-home with no audit row; refused on a quarantine collection, source or target.
        // RDR-229 P2.5: each end by its row (registry cache, else one short read); a row-less target, its prefix.
        QuarantineOrigin.requireNotQuarantine(tenantScope, tenant, "rename", oldCollection);
        QuarantineOrigin.requireNotQuarantine(tenantScope, tenant, "rename", newCollection);
        // nexus-wbfpw.66: the verb's transaction is retried on a 40P01 (the same wrap CatalogRepository.renameCollectionTxn carries).
        boolean[] noop = new boolean[1];   // set by the committed attempt when the one-row regime made this a no-op
        int updated = DeadlockRetry.run("chash.renameCollection " + oldCollection, () -> renameGuard.runRename(tenantScope, tenant, ctx -> {
            RenameGuard.requireRegistryRenamed(ctx, tenant, oldCollection, newCollection);   // the registry rename moved the label: nothing to rewrite
            noop[0] = true;
            return 0;
        }));
        if (noop[0]) RenameNoOpActivity.record("chash", oldCollection, newCollection);   // counted once committed
        return updated;
    }

    // ── is_empty ───────────────────────────────────────────────────────────────

    /**
     * True when no chunk rows exist for this tenant — the "fresh install"
     * guard. Used by {@code nx doc cite} short-circuit.
     *
     * <p>RDR-191 Phase 4 (lane D5, bead nexus-o8dil.48 part 2): was a
     * three-iteration loop over {@code DimTables.CHUNKS} with an early-exit
     * on the first {@code false}. Every dim key now resolves to the SAME
     * unified table, so a populated tenant already short-circuited on
     * iteration 1 (still correct); an EMPTY tenant ran the identical query
     * three times before returning true (wasteful, not wrong). Collapsed
     * to one check.
     */
    public boolean isEmpty(String tenant) {
        DimTables.ChunkTable ch = DimTables.CHUNKS.get(384);
        return tenantScope.withTenant(tenant, ctx ->
            !ctx.fetchExists(ctx.selectOne()
                    .from(ch.table())
                    .where(ch.tenantId().eq(tenant))));
    }

    // ── count_for_collection ───────────────────────────────────────────────────

    /**
     * Return the chunk-row count for {@code collection}. Returns 0 for an
     * unknown collection.
     *
     * <p>RDR-191 Phase 4 (lane D5, bead nexus-o8dil.48 part 2): was a
     * three-iteration loop over {@code DimTables.CHUNKS}, SUMMING a count
     * query against the same physical table three times — a genuine D1-
     * hazard correctness bug post-unification (every row triple-counted,
     * not merely a wasted round trip: table membership no longer implies
     * dim, so the per-dim loop's implicit scoping assumption broke here
     * where the two prior methods' loops happened to stay accidentally
     * correct). Collapsed to one count, no summation.
     */
    public int countForCollection(String tenant, String collection) {
        DimTables.ChunkTable ch = DimTables.CHUNKS.get(384);
        return tenantScope.withTenant(tenant, ctx -> {
            Integer n = ctx.selectCount()
                           .from(ch.table())
                           .where(ch.tenantId().eq(tenant)
                               .and(CHUNKS.COLLECTION_ID.eq(CollectionIds.idOf(tenant, collection))))
                           .fetchOne(0, Integer.class);
            return n != null ? n : 0;
        });
    }

    // ── registered_chashes_for_collection ─────────────────────────────────────

    /**
     * Return every distinct chash present in {@code collection}, hex-encoded
     * (64-hex full digests — RDR-180 natural chunk IDs).
     *
     * <p>Used by the collection-audit coverage probe
     * ({@code collection_audit.py}): one set-difference against T3 chunk IDs
     * replaces the per-page IN-list query. Chunk-backed truth: the audit now
     * compares the chunk store against itself via the same table family,
     * which is exactly the RDR-187 end-state (no derived copy to drift).
     *
     * @param tenant     tenant principal (sets RLS GUC)
     * @param collection physical collection name to query
     * @return set of hex-encoded chashes; empty when collection is unknown
     */
    // RDR-191 Phase 4 (lane D5, bead nexus-o8dil.48 part 2): was a
    // three-iteration loop over DimTables.CHUNKS, adding to a Set so the
    // triplicated fetch was correct-but-wasteful (three redundant round
    // trips) rather than corrupting, unlike countForCollection's sum.
    // Collapsed to one query for the same reason as the other methods in
    // this file: every dim key now resolves to the SAME unified table.
    public Set<String> registeredChashesForCollection(String tenant, String collection) {
        if (collection == null || collection.isBlank()) {
            throw new IllegalArgumentException("collection must not be empty");
        }
        DimTables.ChunkTable ch = DimTables.CHUNKS.get(384);
        return tenantScope.withTenant(tenant, ctx -> {
            Set<String> result = new HashSet<>();
            // ch.chash() is the ChashHex-converted field: fetches as
            // lowercase 64-hex directly.
            for (String hex : ctx.selectDistinct(ch.chash())
                                 .from(ch.table())
                                 .where(ch.tenantId().eq(tenant)
                                     .and(CHUNKS.COLLECTION_ID.eq(CollectionIds.idOf(tenant, collection))))
                                 .fetch(ch.chash())) {
                if (hex != null && !hex.isEmpty()) {
                    result.add(hex);
                }
            }
            return result;
        });
    }
}
