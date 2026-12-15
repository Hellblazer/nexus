// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import org.jooq.DSLContext;
import org.jooq.impl.DSL;

import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.Collection;
import java.util.HexFormat;
import java.util.List;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNK_ORPHANED_AT;
import static dev.nexus.service.jooq.nexus.Tables.CHUNK_PENDING_SWEEP;

/**
 * Shakedown 880-c: the writer's half of {@code nexus.chunk_pending_sweep} (vectors-097), the record of chunks a re-index dropped from a
 * document's manifest and whose post-commit sweep has not run to completion. The reaper's half is
 * {@code ReaperRepository#drainPendingSweep}.
 *
 * <p>Every method takes the caller's {@link DSLContext}, so a row is written in the transaction that dropped the chunk
 * ({@link #record}, {@link #recordFromOrphanClock}) and deleted in the transaction that swept it ({@link #clear}). Nothing here opens a
 * transaction, takes a lock or reads a registry row {@code FOR KEY SHARE}: the collection's id is a plain read of the label the caller's
 * write already locked.
 */
public final class PendingSweep {

    /** Values per INSERT: five columns each, well under the driver's 32767 parameter limit. */
    private static final int INSERT_BATCH = 500;

    private static final org.slf4j.Logger log = org.slf4j.LoggerFactory.getLogger(PendingSweep.class);

    private PendingSweep() {
    }

    /** Deletes every record of the collection with registry id {@code collectionId}: the collection is being deleted and the table has no foreign key to follow it. */
    public static int removeForCollection(DSLContext ctx, String tenant, long collectionId) {
        return ctx.deleteFrom(CHUNK_PENDING_SWEEP)
            .where(CHUNK_PENDING_SWEEP.TENANT_ID.eq(tenant))
            .and(CHUNK_PENDING_SWEEP.COLLECTION_ID.eq(collectionId))
            .execute();
    }

    /**
     * Records {@code hexChashes} (64 hex characters each) as dropped from {@code docId} in {@code collection} (a label), at this
     * transaction's time. A key already recorded is refreshed, so a chunk dropped again starts its clock again.
     *
     * @return the number of keys written
     */
    public static int record(DSLContext ctx, String tenant, String collection, String docId, Collection<String> hexChashes) {
        if (hexChashes.isEmpty()) return 0;
        Long id = collectionId(ctx, tenant, collection);
        if (id == null) {
            log.warn("event=pending_sweep_record_skipped reason=collection_unregistered tenant={} collection={} doc_id={} chashes={}",
                tenant, collection, docId, hexChashes.size());
            return 0;
        }
        List<byte[]> keys = new ArrayList<>(hexChashes.size());
        for (String hex : hexChashes) keys.add(HexFormat.of().parseHex(hex));
        int written = 0;
        for (int from = 0; from < keys.size(); from += INSERT_BATCH) {
            var insert = ctx.insertInto(CHUNK_PENDING_SWEEP, CHUNK_PENDING_SWEEP.TENANT_ID,
                CHUNK_PENDING_SWEEP.COLLECTION_ID, CHUNK_PENDING_SWEEP.CHASH, CHUNK_PENDING_SWEEP.DOC_ID,
                CHUNK_PENDING_SWEEP.RECORDED_AT);
            for (byte[] key : keys.subList(from, Math.min(keys.size(), from + INSERT_BATCH))) {
                insert = insert.values(DSL.val(tenant), DSL.val(id), DSL.val(key), DSL.val(docId), DSL.currentOffsetDateTime());
            }
            written += insert.onConflict(CHUNK_PENDING_SWEEP.TENANT_ID, CHUNK_PENDING_SWEEP.COLLECTION_ID, CHUNK_PENDING_SWEEP.CHASH)
                .doUpdate()
                .set(CHUNK_PENDING_SWEEP.DOC_ID, DSL.excluded(CHUNK_PENDING_SWEEP.DOC_ID))
                .set(CHUNK_PENDING_SWEEP.RECORDED_AT, DSL.excluded(CHUNK_PENDING_SWEEP.RECORDED_AT))
                .execute();
        }
        return written;
    }

    /**
     * For a write whose previous manifest could not be read, so the chashes it dropped are unknown: records the keys the manifest
     * statements of THIS transaction dropped, which the orphaning triggers (vectors-021-3) have already written to
     * {@code chunk_orphaned_at} stamped with the transaction's own time. Keys a manifest row names again (the document's new rows, or
     * another document's) are left out. The triggers do not refresh a stamp written less than an hour earlier, so a key whose stamp
     * was that young keeps its older stamp, is not recorded here, and keeps the reaper's ordinary 30 day rule.
     *
     * @return the number of keys written
     */
    public static int recordFromOrphanClock(DSLContext ctx, String tenant, String collection, String docId) {
        Long id = collectionId(ctx, tenant, collection);
        if (id == null) {
            log.warn("event=pending_sweep_record_skipped reason=collection_unregistered tenant={} collection={} doc_id={} source=orphan_clock",
                tenant, collection, docId);
            return 0;
        }
        return ctx.insertInto(CHUNK_PENDING_SWEEP, CHUNK_PENDING_SWEEP.TENANT_ID, CHUNK_PENDING_SWEEP.COLLECTION_ID,
                CHUNK_PENDING_SWEEP.CHASH, CHUNK_PENDING_SWEEP.DOC_ID, CHUNK_PENDING_SWEEP.RECORDED_AT)
            .select(DSL.select(CHUNK_ORPHANED_AT.TENANT_ID, CHUNK_ORPHANED_AT.COLLECTION_ID, CHUNK_ORPHANED_AT.CHASH,
                        DSL.val(docId), DSL.currentOffsetDateTime())
                .from(CHUNK_ORPHANED_AT)
                .where(CHUNK_ORPHANED_AT.TENANT_ID.eq(tenant))
                .and(CHUNK_ORPHANED_AT.COLLECTION.eq(collection))   // the primary key's prefix (tenant_id, collection, chash)
                .and(CHUNK_ORPHANED_AT.COLLECTION_ID.eq(id))
                .and(CHUNK_ORPHANED_AT.ORPHANED_AT.eq(DSL.currentOffsetDateTime()))
                .and(DSL.notExists(DSL.selectOne().from(CATALOG_DOCUMENT_CHUNKS)
                    .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(CHUNK_ORPHANED_AT.TENANT_ID))
                    .and(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID.eq(CHUNK_ORPHANED_AT.COLLECTION_ID))
                    .and(CATALOG_DOCUMENT_CHUNKS.CHASH.eq(CHUNK_ORPHANED_AT.CHASH)))))
            .onConflict(CHUNK_PENDING_SWEEP.TENANT_ID, CHUNK_PENDING_SWEEP.COLLECTION_ID, CHUNK_PENDING_SWEEP.CHASH)
            .doUpdate()
            .set(CHUNK_PENDING_SWEEP.DOC_ID, DSL.excluded(CHUNK_PENDING_SWEEP.DOC_ID))
            .set(CHUNK_PENDING_SWEEP.RECORDED_AT, DSL.excluded(CHUNK_PENDING_SWEEP.RECORDED_AT))
            .execute();
    }

    /**
     * Deletes the records of {@code hexChashes} in {@code collection}: the sweep that was meant to take them has completed (it took
     * them, or judged them kept, and either way the record has done its work).
     *
     * @return the number of rows deleted
     */
    public static int clear(DSLContext ctx, String tenant, String collection, Collection<String> hexChashes) {
        if (hexChashes.isEmpty()) return 0;
        Long id = collectionId(ctx, tenant, collection);
        if (id == null) return 0;
        List<byte[]> keys = new ArrayList<>(hexChashes.size());
        for (String hex : hexChashes) keys.add(HexFormat.of().parseHex(hex));
        int deleted = 0;
        for (int from = 0; from < keys.size(); from += INSERT_BATCH) {
            deleted += ctx.deleteFrom(CHUNK_PENDING_SWEEP)
                .where(CHUNK_PENDING_SWEEP.TENANT_ID.eq(tenant))
                .and(CHUNK_PENDING_SWEEP.COLLECTION_ID.eq(id))
                .and(CHUNK_PENDING_SWEEP.CHASH.in(keys.subList(from, Math.min(keys.size(), from + INSERT_BATCH))))
                .execute();
        }
        return deleted;
    }

    /** The registry id of {@code label} for {@code tenant} (live row first), or null when none is registered. */
    private static Long collectionId(DSLContext ctx, String tenant, String label) {
        return ctx.select(CollectionIds.idOf(tenant, label)).fetchOne(0, Long.class);
    }

    /** The instant the drain ages a chunk's clocks to: before any grace. */
    public static final OffsetDateTime AGED = OffsetDateTime.parse("1970-01-01T00:00:00Z");
}
