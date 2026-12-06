// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNK_ORPHANED_AT;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.LatchedRename;
import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.CollectionIds;
import org.junit.jupiter.api.Test;

import java.time.OffsetDateTime;

/**
 * The orphaning record ({@code nexus.chunk_orphaned_at}) rides its chunk through the REAL rename route ({@code CatalogRepository.renameCollection}).
 * Before RDR-229 P4.0 stage B it did so by {@code nexus.chunks}' ON UPDATE CASCADE, because the name-path rename rewrote the chunk's collection name.
 * The one-row rename rewrites no chunk and no record: both keep their {@code collection_id}, and the registry row takes the new label, so the record
 * belongs to the renamed collection by its id. This class holds that one test on a store of its own: latching a store drops the name foreign keys, and
 * the cascade tests of {@link ChunkIsReapableIntegrationTest} need them.
 */
class ChunkOrphanedAtOneRowRenameTest extends ChunkReapableTestBase {

    @Test
    void aRecordBelongsToTheRenamedCollectionThroughTheRenameRoute_byItsUnchangedId() throws Exception {
        String t = "reap-record-rename-route";
        String from = "knowledge__reap-rn-from__minilm-l6-v2-384__v1";
        String to = "knowledge__reap-rn-to__minilm-l6-v2-384__v1";
        register(t, from);
        String hex = orphan(t, from, "renamed", DAYS_40);
        recordOrphaning(t, from, hex, DAYS_40);
        su(LatchedRename::latch);
        long[] id = new long[1];
        su(ctx -> id[0] = CollectionIds.require(ctx, t, from));

        new CatalogRepository(tenantScope, () -> true, LatchedRename.guard()).renameCollection(t, from, to);

        long[] after = new long[1];
        su(ctx -> after[0] = CollectionIds.require(ctx, t, to));
        assertThat(after[0]).as("the registry row took the new label and kept its id").isEqualTo(id[0]);
        OffsetDateTime[] recorded = new OffsetDateTime[1];
        su(ctx -> recorded[0] = ctx.select(CHUNK_ORPHANED_AT.ORPHANED_AT).from(CHUNK_ORPHANED_AT)
            .where(CHUNK_ORPHANED_AT.TENANT_ID.eq(t).and(CHUNK_ORPHANED_AT.COLLECTION_ID.eq(id[0])).and(CHUNK_ORPHANED_AT.CHASH.eq(bytes(hex))))
            .fetchOne(0, OffsetDateTime.class));
        assertThat(recorded[0]).as("the record is still on the renamed collection's id: nothing cascaded, nothing moved").isNotNull();
        long[] n = new long[1];
        su(ctx -> n[0] = ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(t).and(CHUNKS.COLLECTION_ID.eq(id[0])).and(CHUNKS.CHASH.eq(bytes(hex)))));
        assertThat(n[0]).as("and so is its chunk").isEqualTo(1);
    }
}
