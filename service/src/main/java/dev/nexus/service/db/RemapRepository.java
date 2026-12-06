// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.datamove.Gate3;
import org.jooq.Condition;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.impl.DSL;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.Comparator;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CHASH_REMAP;

/**
 * RDR-186 bead nexus-146xx.4 — jOOQ-based chash_remap repository.
 *
 * <p>The engine-side write path for the wire re-identification map
 * ({@code nexus.chash_remap}, remap-001-baseline.xml), replacing the client's
 * local {@code chash_remap.db} write path ({@code ChashRemapStore.record_batch},
 * {@code src/nexus/migration/wire_reid.py}). All access routes through
 * {@link TenantScope#withTenant} so every row is stamped with the tenant GUC
 * and enforced by FORCE RLS.
 *
 * <p><strong>RF-186-1:</strong> this repository exposes raw-fact operations
 * only — record and clear. There is no verdict read or write surface, and
 * none may ever be added (Gap-4 pin; see the remap-001 changelog header).
 * The live-membership read ({@code membership(...)} / {@code
 * nexus.remap_membership()}) was itself DELETED at nexus-lgdel.l2 — an
 * orphaned surface with zero production callers, not a verdict surface
 * (RF-186-1 was never about it), but gone all the same.
 *
 * <p>Batch semantics mirror the SQLite store: {@link #recordBatch} is ONE
 * transaction (the RDR-185 r2 ordering unit — the map batch commits
 * atomically-with-or-before the data it describes), upserting on the
 * {@code (tenant_id, source_collection, old_id)} natural key so resume
 * re-derivation is idempotent.
 */
public final class RemapRepository {

    private static final Logger log = LoggerFactory.getLogger(RemapRepository.class);

    /**
     * Maximum entries per {@link #recordBatch} call — the chroma_quotas
     * MAX_RECORDS_PER_WRITE (300) heritage cap the bead mandates: the client
     * already pages its writes at this bound, so the endpoint enforces the
     * same contract rather than accepting unbounded bodies.
     */
    public static final int MAX_BATCH = 300;

    /** One old-id → new-chash fact (mirrors the Python {@code RemapEntry}). */
    public record RemapEntry(
            String sourceCollection,
            String oldId,
            String newChash,
            String targetCollection,
            String provenance) {}

    // the conflict keys are ArbiterTwins' name and id columns for the table, not retyped here. The name key is resolved when the upsert
    // takes it (before gate 3), never at class load: P4.1 drops the name columns, and a class that resolved them in its initializer
    // would not load. The upsert is a write (P4.1 A3b's); only the class's load is stage B's.
    private static Field<?>[] nameKey() {
        return CollectionKey.fields(CHASH_REMAP, TwinKeyUpsert.pair("chash_remap").orElseThrow().nameKey());
    }

    private static final Field<?>[] ID_KEY = CollectionKey.fields(CHASH_REMAP, TwinKeyUpsert.pair("chash_remap").orElseThrow().idKey());

    private final TenantScope tenantScope;
    private final Gate3 gate3;

    public RemapRepository(TenantScope tenantScope) {
        this(tenantScope, Gate3.never());
    }

    /**
     * RDR-229 P3.5c took gate 3 here for the readers' choice between the name and the id column. P4.0 stage B (nexus-p2m1x.34) reads the
     * id always (the name column is P4.1's to drop); gate 3 now chooses only the upsert's arbiter, a write that P4.1 A3b reduces to the id.
     */
    public RemapRepository(TenantScope tenantScope, Gate3 gate3) {
        this.tenantScope = tenantScope;
        this.gate3 = java.util.Objects.requireNonNull(gate3, "gate3");
    }

    // chash_remap is history with no registry foreign key (linda 2026-11-23): a value matches the row's id, which is the collection the
    // value names now. The row keeps no name after P4.1, so a label with no registry row matches nothing ({@link LedgerLabels}).
    private Condition sourceIs(String tenant, String c) {
        return LedgerLabels.is(tenant, CHASH_REMAP.SOURCE_COLLECTION_ID, c);
    }

    /**
     * Persist one map batch in ONE transaction (the r2 ordering unit).
     *
     * <p>Upserts: re-recording the same {@code (tenant, source_collection,
     * old_id)} replaces the fact — resume re-derivation is deterministic, so
     * this is idempotent in practice (mirrors {@code ChashRemapStore
     * .record_batch}'s ON CONFLICT DO UPDATE).
     *
     * <p>Within-batch duplicates of the same {@code (source_collection,
     * old_id)} key are collapsed keeping the LAST occurrence (matching
     * {@code executemany}'s sequential overwrite) — a multi-VALUES INSERT
     * cannot affect the same row twice. Entries are sorted by the conflict
     * key for a global lock order (the nexus-ps9wb deadlock class).
     *
     * @return number of rows written (after within-batch dedup)
     * @throws IllegalArgumentException on empty/oversized batch or invalid entry
     */
    public int recordBatch(String tenant, List<RemapEntry> entries) {
        if (entries == null || entries.isEmpty()) return 0;
        if (entries.size() > MAX_BATCH) {
            throw new IllegalArgumentException(
                "batch too large: " + entries.size() + " entries (max " + MAX_BATCH
                + " — page the batch, chroma_quotas MAX_RECORDS_PER_WRITE heritage)");
        }
        for (RemapEntry e : entries) {
            requireNonBlank(e.sourceCollection(), "source_collection");
            requireNonBlank(e.oldId(), "old_id");
            requireNonBlank(e.targetCollection(), "target_collection");
            requireNonBlank(e.provenance(), "provenance");
            // RDR-194 D3 (bead nexus-tk070.p2): the 32-hex era-fact
            // tolerance this guard used to mirror is GONE with the column
            // itself — chash_remap.new_chash is bytea now, CHECKed
            // octet_length=32 (remap-003-new-chash-bytea.xml), which is
            // 64-hex-decoded only. cloud-count-2 (T2 [22670]) measured the
            // live chash_remap at exactly ZERO rows, so there was no live
            // 32-hex population this guard needed to keep admitting — the
            // tolerance dies with the conversion, not ahead of it or after
            // it. This guard now enforces the same canonical form
            // RemapHandler.normalizeChash already enforces for NEW facts at
            // the HTTP boundary (Chash.requireCanonical), rather than
            // mirroring a DB CHECK that no longer tolerates 32-hex either.
            requireCanonicalNewChash(e.newChash());
        }

        // LAST occurrence wins (executemany overwrite semantics), then sort by
        // the conflict key for one global lock order. Keyed by the two-element
        // list, not a delimited string — old_id is an open-ended TEXT field
        // (any pre-remap id), so no delimiter choice is collision-safe.
        Map<List<String>, RemapEntry> byKey = new LinkedHashMap<>();
        for (RemapEntry e : entries) {
            byKey.put(List.of(e.sourceCollection(), e.oldId()), e);
        }
        List<RemapEntry> deduped = byKey.values().stream()
                .sorted(Comparator.comparing(RemapEntry::sourceCollection)
                                  .thenComparing(RemapEntry::oldId))
                .toList();

        OffsetDateTime now = OffsetDateTime.now(ZoneOffset.UTC);
        tenantScope.withTenant(tenant, ctx -> {
            // RDR-229 P3.1: the id of each name in this write, read in this transaction. An unregistered name is
            // refused typed (the 422 every collection-scoped writer raises) instead of by the CHECK's 23514.
            // RDR-229 P3.5a: every collection of the batch read FOR KEY SHARE at once, in id order (the order a verb locks in), before
            // any row work; the per-name reads below answer from the memo
            java.util.List<String> touched = new java.util.ArrayList<>();
            for (RemapEntry e : deduped) {
                touched.add(e.sourceCollection());
                touched.add(e.targetCollection());
            }
            CollectionRegistry.requireAllForWrite(ctx, tenant, touched);
            var ids = new HashMap<String, Long>();
            var current = new HashMap<String, String>();   // each name as asked -> the registry row's CURRENT label (the id is the identity)
            for (RemapEntry e : deduped) {
                for (String n : new String[] {e.sourceCollection(), e.targetCollection()}) {
                    current.computeIfAbsent(n, k -> CollectionRegistry.requireForWrite(ctx, tenant, k).label());
                    ids.computeIfAbsent(n, k -> CollectionIds.require(ctx, tenant, k));
                }
            }
            var insert = ctx.insertInto(CHASH_REMAP,
                    CHASH_REMAP.TENANT_ID, CHASH_REMAP.SOURCE_COLLECTION,
                    CHASH_REMAP.OLD_ID, CHASH_REMAP.NEW_CHASH,
                    CHASH_REMAP.TARGET_COLLECTION, CHASH_REMAP.CREATED_AT,
                    CHASH_REMAP.PROVENANCE,
                    CHASH_REMAP.SOURCE_COLLECTION_ID, CHASH_REMAP.TARGET_COLLECTION_ID);
            var step = insert.values(tenant,
                    current.get(deduped.get(0).sourceCollection()), deduped.get(0).oldId(),
                    newChashBytes(deduped.get(0).newChash()), current.get(deduped.get(0).targetCollection()),
                    now, deduped.get(0).provenance(),
                    ids.get(deduped.get(0).sourceCollection()), ids.get(deduped.get(0).targetCollection()));
            for (int i = 1; i < deduped.size(); i++) {
                RemapEntry e = deduped.get(i);
                step = step.values(tenant, current.get(e.sourceCollection()), e.oldId(),
                        newChashBytes(e.newChash()), current.get(e.targetCollection()), now, e.provenance(),
                        ids.get(e.sourceCollection()), ids.get(e.targetCollection()));
            }
            final var rows = step;
            final boolean byId1 = gate3.holds();
            TwinKeyUpsert.run(ctx, "chash_remap", byId1 ? TwinKeyUpsert.Arbiter.ID_KEY : TwinKeyUpsert.Arbiter.NAME_KEY,
                c -> { Field<?>[] key = byId1 ? ID_KEY : nameKey(); return rows.onConflict(key)
                .doUpdate()
                .set(CHASH_REMAP.NEW_CHASH, DSL.field("EXCLUDED.new_chash", byte[].class))
                .set(CHASH_REMAP.TARGET_COLLECTION, DSL.field("EXCLUDED.target_collection", String.class))
                .set(CHASH_REMAP.CREATED_AT, DSL.field("EXCLUDED.created_at", OffsetDateTime.class))
                .set(CHASH_REMAP.PROVENANCE, DSL.field("EXCLUDED.provenance", String.class))
                // the conflict branch re-stamps both ids: a row not stamped yet has names and no ids
                .set(CHASH_REMAP.SOURCE_COLLECTION_ID, DSL.field("EXCLUDED.source_collection_id", Long.class))
                .set(CHASH_REMAP.TARGET_COLLECTION_ID, DSL.field("EXCLUDED.target_collection_id", Long.class))
                .execute(); });
            return null;
        });
        log.info("event=remap_record_batch tenant={} entries={} deduped={}",
                tenant, entries.size(), deduped.size());
        return deduped.size();
    }

    /**
     * Clear one leg's map rows — the rollback absence-encoding (RDR-186 D2).
     *
     * <p>The CALLER (client bead .8, {@code rollback_collections}) owns the
     * ordering discipline: this is invoked ONLY after the whole leg's
     * {@code target_after} verification — never eagerly, never per-page.
     * This method just deletes.
     *
     * <p>{@code targetCollection} is REQUIRED (critic-146xx-4-5): a leg is the
     * {@code (source, target)} PAIR — the granularity {@code target_collection}
     * was added to the schema for (RDR-185 .13 r2/C2 co-residency). A
     * whole-source wide clear would silently delete a co-resident sibling
     * leg's still-valid claims when rolling back one leg; if a genuine
     * all-legs bulk clear is ever needed it gets its own distinctly-named
     * operation so intent is visible at the call site.
     *
     * @return rows deleted
     */
    public int clearLeg(String tenant, String sourceCollection, String targetCollection) {
        requireNonBlank(sourceCollection, "source_collection");
        requireNonBlank(targetCollection, "target_collection");
        // a leg that is a deleted collection's stand-in (what the reads show for it) names its id; no registry row exists to lock or to read
        Long sourceStandIn = LedgerLabels.standInId(sourceCollection);
        Long targetStandIn = LedgerLabels.standInId(targetCollection);
        int deleted = tenantScope.withTenant(tenant, ctx -> {
            // P3.5a: a request naming either live leg reads that leg first, FOR KEY SHARE, in this transaction
            var labelled = new java.util.ArrayList<String>();
            if (sourceStandIn == null) labelled.add(sourceCollection);
            if (targetStandIn == null) labelled.add(targetCollection);
            if (!labelled.isEmpty()) {
                CollectionRegistry.requireAllForWrite(ctx, tenant, labelled);   // the live legs, id order
            }
            // each live leg by the id of the row the request names (a row renamed in place since the route boundary resolved its id bears another
            // label, and the id is the identity); a leg whose collection is gone has no row to name and clears nothing unless it is named by id
            Long sourceId = sourceStandIn != null ? sourceStandIn
                : RequestedCollectionRead.require(ctx, tenant, sourceCollection).map(CollectionRow::collectionId).orElse(null);
            Long targetId = targetStandIn != null ? targetStandIn
                : RequestedCollectionRead.require(ctx, tenant, targetCollection).map(CollectionRow::collectionId).orElse(null);
            return sourceId == null || targetId == null ? 0 : deleteLeg(ctx, tenant, sourceId, targetId);
        });
        log.info("event=remap_clear_leg tenant={} source={} target={} deleted={}",
                tenant, sourceCollection, targetCollection, deleted);
        return deleted;
    }

    /**
     * {@link #clearLeg} for a leg named by collection id: the only way to name the leg of a collection whose registry row is deleted
     * (a ledger row keeps its id and no label), and the same as the label form for a live one. Takes no registry lock: an id is never
     * reused, so the rows it names cannot be another collection's.
     */
    public int clearLegById(String tenant, long sourceCollectionId, long targetCollectionId) {
        int deleted = tenantScope.withTenant(tenant, ctx -> deleteLeg(ctx, tenant, sourceCollectionId, targetCollectionId));
        log.info("event=remap_clear_leg tenant={} source_id={} target_id={} deleted={}",
                tenant, sourceCollectionId, targetCollectionId, deleted);
        return deleted;
    }

    private static int deleteLeg(org.jooq.DSLContext ctx, String tenant, long sourceId, long targetId) {
        return ctx.deleteFrom(CHASH_REMAP)
           .where(CHASH_REMAP.TENANT_ID.eq(tenant))
           .and(CHASH_REMAP.SOURCE_COLLECTION_ID.eq(sourceId))
           .and(CHASH_REMAP.TARGET_COLLECTION_ID.eq(targetId))
           .execute();
    }

    /**
     * One source collection's facts: {@code [old_id, new_chash,
     * target_collection]} rows — the client {@code entries_for_collection} /
     * {@code entries_with_targets} read shape (rollback + cascade, bead .6/.8).
     */
    public List<Map<String, String>> entriesForCollection(String tenant, String sourceCollection) {
        requireNonBlank(sourceCollection, "source_collection");
        return tenantScope.withTenant(tenant, ctx -> {
            // the target as a label (the registry's name of its id, blank for a deleted collection) with its id and whether it is gone
            var target = LedgerLabels.label(tenant, CHASH_REMAP.TARGET_COLLECTION_ID);
            var gone = LedgerLabels.gone(tenant, CHASH_REMAP.TARGET_COLLECTION_ID);
            return ctx.select(CHASH_REMAP.OLD_ID, CHASH_REMAP.NEW_CHASH, target, CHASH_REMAP.TARGET_COLLECTION_ID, gone)
               .from(CHASH_REMAP)
               .where(CHASH_REMAP.TENANT_ID.eq(tenant)
                       .and(sourceIs(tenant, sourceCollection)))
               .orderBy(CHASH_REMAP.OLD_ID)
               .fetch(r -> {
                   var m = new LinkedHashMap<String, String>();
                   m.put("old_id", r.value1());
                   m.put("new_chash", newChashHex(r.value2()));
                   m.put("target_collection", LedgerLabels.shown(r.value3(), r.value4()));
                   if (r.value4() != null) {
                       m.put("target_collection_id", String.valueOf(r.value4()));
                   }
                   m.put("target_gone", String.valueOf(r.value5()));
                   return m;
               });
        });
    }

    /** Page-size ceiling for {@link #pairs} (mirrors the store-list paging shape). */
    public static final int MAX_PAGE = 1000;

    /**
     * Paged global {@code (old_id, new_chash)} view — the remap cascade's
     * input ({@code all_pairs}). Deterministically ordered by
     * {@code (source_collection_id, old_id)} so OFFSET pagination is stable.
     */
    public List<List<String>> pairs(String tenant, int limit, int offset) {
        if (limit < 1 || limit > MAX_PAGE) {
            throw new IllegalArgumentException("limit must be 1.." + MAX_PAGE + ", got " + limit);
        }
        if (offset < 0) {
            throw new IllegalArgumentException("offset must be >= 0, got " + offset);
        }
        return tenantScope.withTenant(tenant, ctx ->
            ctx.select(CHASH_REMAP.OLD_ID, CHASH_REMAP.NEW_CHASH)
               .from(CHASH_REMAP)
               .where(CHASH_REMAP.TENANT_ID.eq(tenant))
               .orderBy(CHASH_REMAP.SOURCE_COLLECTION_ID, CHASH_REMAP.OLD_ID)
               .limit(limit)
               .offset(offset)
               .fetch(r -> List.of(r.value1(), newChashHex(r.value2()))));
    }

    /**
     * Total fact-row count for the tenant (optionally one source collection) —
     * ONE cheap round trip serving both .6 design inputs: the
     * probe-before-fetch short-circuit (skip the paged /pairs scan when the
     * count is unchanged since the last clean check, the nexus-vgtff pattern)
     * and the paged-read torn-read reconcile (count before and after paging;
     * mismatch = could-not-tell, never silently accepted).
     */
    public long count(String tenant, String sourceCollection) {
        return tenantScope.withTenant(tenant, ctx -> {
            var where = CHASH_REMAP.TENANT_ID.eq(tenant);
            if (sourceCollection != null && !sourceCollection.isBlank()) {
                where = where.and(sourceIs(tenant, sourceCollection));
            }
            return (long) ctx.fetchCount(CHASH_REMAP, where);
        });
    }

    /**
     * Distinct source collections, the registry's label of each source id; a source whose collection is deleted has no label and is listed
     * under {@link LedgerLabels#shown}'s stand-in for its id. The prior-collections (source-gone) probe input.
     */
    public List<String> sourceCollections(String tenant) {
        return tenantScope.withTenant(tenant, ctx -> {
            // the distinct ids first (few), then the registry label of each once
            var ids = ctx.selectDistinct(CHASH_REMAP.SOURCE_COLLECTION_ID.as("cid"))
                .from(CHASH_REMAP).where(CHASH_REMAP.TENANT_ID.eq(tenant)).asTable("ckids");
            var cc = CATALOG_COLLECTIONS.as("ckrl");
            Field<Long> cid = ids.field("cid", Long.class);
            return ctx.select(cid, cc.NAME).from(ids).leftJoin(cc)
                   .on(cc.TENANT_ID.eq(tenant).and(cc.COLLECTION_ID.eq(cid)))
                   .fetch(r -> LedgerLabels.shown(r.value2(), r.value1())).stream().sorted().distinct().toList();
        });
    }

    private static void requireNonBlank(String value, String field) {
        if (value == null || value.isBlank()) {
            throw new IllegalArgumentException("'" + field + "' must not be blank");
        }
    }

    /**
     * RDR-194 D3: reject anything that is not the canonical 64-lowercase-hex
     * form, with a teaching message naming the remedy for a caller that
     * somehow still holds a non-canonical value — re-index the source to
     * mint a canonical 64-hex chash (nexus-lgdel.l1: the former {@code
     * nexus.chash_alias} legacy-reference resolution route is retired), or
     * clear the unresolvable leg via {@code POST /v1/remap/clear_leg} — this
     * repository never silently truncates, pads, or widens to admit either.
     */
    private static void requireCanonicalNewChash(String newChash) {
        try {
            Chash.requireCanonical(newChash, "'new_chash'");
        } catch (IllegalArgumentException e) {
            throw new IllegalArgumentException(e.getMessage()
                + " — re-index the source to mint a canonical 64-hex chash, "
                + "or clear the unresolvable leg via POST /v1/remap/clear_leg");
        }
    }

    /** Hex -> the bytea storage form (the repository is the hex/bytes seam). */
    private static byte[] newChashBytes(String newChashHex) {
        return Chash.fromHex(newChashHex).toBytes();
    }

    /** Bytea -> the wire-hex form (D0.8: the wire contract stays 64-hex). */
    private static String newChashHex(byte[] newChashBytes) {
        return Chash.fromSha256Bytes(newChashBytes).toHex();
    }
}
