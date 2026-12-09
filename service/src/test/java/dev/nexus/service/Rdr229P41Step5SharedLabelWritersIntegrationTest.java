// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.CollectionRetiredIdException;
import org.jooq.DSLContext;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;


/**
 * RDR-229 P4.1 step 5, Phase F fix round (nexus-p2m1x.35; bob's B1 and C1, linda's A5 census items 8, 9, 10 and 16 to 21): the registry writers that were keyed by label, on the schema step 5
 * leaves, where a tombstone and a live row share tenant, label and model. A statement that names the label alone reaches both rows.
 * <ul>
 *   <li>The ghost sweep's dormant and live marks are keyed by the swept row's id: a tombstone with no stored vectors does not mark the live row of its label dormant.</li>
 *   <li>The owner re-derivation after a supersede writes the live successor, not the tombstones that bear its label.</li>
 *   <li>The delete of a collection removes the retired rows that name it by id: a rename's tombstone of label A, with a new live collection C that took label A, loses only the tombstone when B
 *       is deleted, whether C is empty (it is not deleted with it) or holds content (the delete does not fail on C's rows).</li>
 * </ul>
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41Step5SharedLabelWritersIntegrationTest {

    private static final String TENANT = "step5-shared";
    private static final String MODEL = "bge-base-en-v15-768";

    private PostDropWriterEnv env;
    private CatalogRepository repo;

    @BeforeAll
    void start() throws Exception {
        env = PostDropWriterEnv.start();
        repo = new CatalogRepository(env.scope);
        env.su(ctx -> {
            PgContainerHelper.ensureTenantPartitions(ctx, TENANT);
            return null;
        });
    }

    @AfterAll
    void stop() {
        if (env != null) env.close();
    }

    private static void row(DSLContext ctx, long id, String name, String owner, Long successor) {
        var insert = ctx.insertInto(CATALOG_COLLECTIONS)
            .set(CATALOG_COLLECTIONS.TENANT_ID, TENANT).set(CATALOG_COLLECTIONS.COLLECTION_ID, id).set(CATALOG_COLLECTIONS.NAME, name)
            .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "knowledge").set(CATALOG_COLLECTIONS.OWNER_ID, owner)
            .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, MODEL).set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
            .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "live");
        if (successor != null) insert.set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, successor);
        insert.execute();
    }

    private String lifecycle(long id) {
        return env.su(ctx -> ctx.select(CATALOG_COLLECTIONS.LIFECYCLE_STATE).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)).fetchOne(CATALOG_COLLECTIONS.LIFECYCLE_STATE));
    }

    private boolean exists(long id) {
        return env.su(ctx -> ctx.fetchExists(DSL.selectOne().from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id))));
    }

    // -- the ghost sweep (census 16, 17, 18) --------------------------------------------------------------------------------

    @Test
    void aTombstoneWithNoStoredVectorsDoesNotMarkTheLiveRowOfItsLabelDormant() {
        // C is live and holds a chunk; B is a live successor; T is a tombstone of label A that names B and holds a document (so it is not a ghost) but has no vectors
        env.su(ctx -> {
            row(ctx, 720_001L, "sw-b", "sw-b-owner", null);
            row(ctx, 720_002L, "sw-a", "sw-a-old-owner", 720_001L);   // T: the tombstone of label sw-a
            row(ctx, 720_003L, "sw-a", "sw-a-new-owner", null);       // C: the live row that took the label
            ctx.insertInto(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.TENANT_ID, TENANT).set(CATALOG_DOCUMENTS.TUMBLER, "1.1.720002")
                .set(CATALOG_DOCUMENTS.TITLE, "held by the tombstone").set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, 720_002L).execute();
            return null;
        });
        env.chunk(TENANT, 720_003L, "ab".repeat(32));
        repo.sweepGhostsAndMarkDormant(TENANT);
        assertThat(lifecycle(720_003L)).as("the live row of the label has vectors and stays live; the tombstone's empty stats are not its own").isEqualTo("live");
        repo.sweepGhostsAndMarkDormant(TENANT);
        assertThat(lifecycle(720_003L)).as("and a second sweep does not flip it either way").isEqualTo("live");
        assertThat(lifecycle(720_002L)).as("the tombstone with no vectors is the row marked").isEqualTo("dormant");
    }

    // -- the owner re-derivation after a supersede (census 8, 9, 21) ---------------------------------------------------------

    /** The version stamp of a registry row (xmin as text): a write of the row, a no-op one included, gives it a new version, a row lock does not. */
    private String version(long id) {
        return env.su(ctx -> ctx.select(DSL.field(DSL.name("xmin")).cast(SQLDataType.VARCHAR)).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)).fetchOne(0, String.class));
    }

    @Test
    void theOwnerRederivationAfterASupersedeWritesTheLiveSuccessorAndNotTheTombstonesOfItsLabel() {
        env.su(ctx -> {
            row(ctx, 721_001L, "ow-src", "ow-src-owner", null);
            row(ctx, 721_002L, "ow-a", "ow-a-old-owner", 721_001L);   // T: a tombstone of label ow-a
            row(ctx, 721_003L, "ow-a", "ow-a-new-owner", null);       // C: the live row of the label, the successor to be
            return null;
        });
        String tombstoneBefore = version(721_002L);
        String successorBefore = version(721_003L);
        repo.supersedeCollection(TENANT, "ow-src", null, "ow-a", null, null);
        assertThat(version(721_003L)).as("the no-op owner write reached the live successor (non-vacuity: the row was written)").isNotEqualTo(successorBefore);
        assertThat(version(721_002L)).as("and not the tombstone that bears its label").isEqualTo(tombstoneBefore);
    }

    // -- the delete of a collection (census 10, 19, 20) ----------------------------------------------------------------------

    @Test
    void deletingTheSuccessorRemovesItsTombstone_andAnEmptyLiveRowThatTookTheTombstonesLabelSurvives() {
        env.su(ctx -> {
            row(ctx, 722_001L, "dl-b", "dl-b-owner", null);
            row(ctx, 722_002L, "dl-a", "dl-a-old-owner", 722_001L);   // the rename's tombstone of dl-a, naming B
            row(ctx, 722_003L, "dl-a", "dl-a-new-owner", null);       // C took the label; it is empty
            return null;
        });
        repo.deleteCollection(TENANT, "dl-b", false);
        assertThat(exists(722_001L)).as("B is gone").isFalse();
        assertThat(exists(722_002L)).as("its empty tombstone goes with it").isFalse();
        assertThat(exists(722_003L)).as("C, an empty live row of the tombstone's label, is not deleted by name").isTrue();
    }

    @Test
    void deletingTheSuccessorSucceeds_whenALiveRowThatTookTheTombstonesLabelHoldsContent() {
        env.su(ctx -> {
            row(ctx, 723_001L, "dc-b", "dc-b-owner", null);
            row(ctx, 723_002L, "dc-a", "dc-a-old-owner", 723_001L);
            row(ctx, 723_003L, "dc-a", "dc-a-new-owner", null);       // C holds a chunk
            return null;
        });
        env.chunk(TENANT, 723_003L, "cd".repeat(32));
        repo.deleteCollection(TENANT, "dc-b", false);   // before the fix C's chunk was read as the tombstone's own and the tombstone stayed
        assertThat(exists(723_001L)).isFalse();
        assertThat(exists(723_002L)).as("the tombstone holds nothing and goes").isFalse();
        assertThat(exists(723_003L)).as("C and its chunk are untouched").isTrue();
    }

    // -- the delete by id (marlowe's question: is the purge scoped by the id or the label?) ------------------------------------

    private int chunks(long id) {
        return env.su(ctx -> ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(TENANT).and(CHUNKS.COLLECTION_ID.eq(id))));
    }

    @Test
    void aDeleteByTheIdOfATombstoneIsRefusedAndPurgesNothingOfTheLiveRowThatTookItsLabel() {
        env.su(ctx -> {
            row(ctx, 724_001L, "di-b", "di-b-owner", null);
            row(ctx, 724_002L, "di-a", "di-a-old-owner", 724_001L);   // T: a tombstone of label di-a
            row(ctx, 724_003L, "di-a", "di-a-new-owner", null);       // C: the live row that took the label, with a chunk
            return null;
        });
        env.chunk(TENANT, 724_003L, "ef".repeat(32));
        env.chunk(TENANT, 724_002L, "01".repeat(32));
        assertThatThrownBy(() -> repo.deleteCollectionById(TENANT, "di-a", 724_002L, false)).isInstanceOf(CollectionRetiredIdException.class);
        assertThat(chunks(724_003L)).as("the live row's chunk is untouched by a delete of the tombstone's id").isEqualTo(1);
        assertThat(chunks(724_002L)).as("and so is the tombstone's own").isEqualTo(1);
        assertThat(exists(724_002L) && exists(724_003L)).isTrue();
    }

    @Test
    void aDeleteByTheIdOfTheLiveRowPurgesThatRowsChunksAndLeavesTheTombstonesOfItsLabel() {
        env.su(ctx -> {
            row(ctx, 725_001L, "dj-b", "dj-b-owner", null);
            row(ctx, 725_002L, "dj-a", "dj-a-old-owner", 725_001L);
            row(ctx, 725_003L, "dj-a", "dj-a-new-owner", null);
            return null;
        });
        env.chunk(TENANT, 725_003L, "23".repeat(32));
        env.chunk(TENANT, 725_002L, "45".repeat(32));
        repo.deleteCollectionById(TENANT, "dj-a", 725_003L, false);
        assertThat(chunks(725_003L)).as("the purge is of the id: the live row's chunk is gone").isZero();
        assertThat(chunks(725_002L)).as("the tombstone's chunk, which bears the same label, is not reached").isEqualTo(1);
        assertThat(exists(725_003L)).as("the live row is deleted").isFalse();
        assertThat(exists(725_002L)).as("the tombstone holds content and stays").isTrue();
    }
}
