// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.nexus.service.db.CatalogRepository;
import org.jooq.DSLContext;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;


/**
 * RDR-229 P4.1 step 5, Phase F (nexus-p2m1x.35; linda's A5 review, D6): the re-embed runner's delete of its source at cutover, on the schema step 5 leaves. The source S is retired by then
 * (superseded by the target) and its label may have been reused by a live collection L. A delete by the label reads L; a delete by the id the job stores reads S: only S, its rows and the
 * retired rows that name S go, and L, the retired rows that name L, and the target stay.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41Step5CutoverDeleteBySourceIdIntegrationTest {

    private static final String TENANT = "step5-cutover";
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

    private boolean exists(long id) {
        return env.su(ctx -> ctx.fetchExists(DSL.selectOne().from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id))));
    }

    private int chunks(long id) {
        return env.su(ctx -> ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(TENANT).and(CHUNKS.COLLECTION_ID.eq(id))));
    }

    /** T target; S the retired source (label A) with its own retired predecessor PS; L the live row that reused label A, with its own retired predecessor PL. */
    private void world(long base, String label) {
        env.su(ctx -> {
            row(ctx, base + 1, label + "-t", label + "-t-owner", null);
            row(ctx, base + 2, label, label + "-s-owner", base + 1);      // S: retired, superseded by T
            row(ctx, base + 3, label + "-ps", label + "-ps-owner", base + 2);   // PS: a retired row naming S
            row(ctx, base + 4, label, label + "-l-owner", null);          // L: live, reused S's label
            row(ctx, base + 5, label + "-pl", label + "-pl-owner", base + 4);   // PL: a retired row naming L
            return null;
        });
        env.chunk(TENANT, base + 2, "a1".repeat(32));
        env.chunk(TENANT, base + 4, "b2".repeat(32));
    }

    @Test
    void theDeleteByTheSourcesIdRemovesTheSourceAndItsOwnPredecessorsOnly() {
        world(731_000L, "cu-id");
        repo.deleteSupersededSourceById(TENANT, "cu-id", 731_002L);
        assertThat(exists(731_002L)).as("the source is gone").isFalse();
        assertThat(chunks(731_002L)).as("with its rows").isZero();
        assertThat(exists(731_003L)).as("its own retired predecessor goes with it").isFalse();
        assertThat(exists(731_004L)).as("the live row that reused the label is not touched").isTrue();
        assertThat(chunks(731_004L)).as("nor its rows").isEqualTo(1);
        assertThat(exists(731_005L)).as("nor the retired row that names it").isTrue();
        assertThat(exists(731_001L)).as("nor the target").isTrue();
    }

    @Test
    void controlTheDeleteByTheLabelTakesTheLiveHolderAndItsPredecessors_whichIsWhyTheRunnerDoesNotUseIt() {
        world(732_000L, "cu-lb");
        repo.deleteCollection(TENANT, "cu-lb");
        assertThat(exists(732_004L)).as("the label resolves to the live holder, which is deleted").isFalse();
        assertThat(exists(732_005L)).as("with the retired row that names it").isFalse();
        assertThat(exists(732_002L)).as("while the source it was meant for stays").isTrue();
        assertThat(exists(732_003L)).as("with its predecessor").isTrue();
    }

    @Test
    void whereNoRowReusedTheLabelTheDeleteByIdIsTheDeleteTheLabelWas() {
        env.su(ctx -> {
            row(ctx, 733_001L, "cu-n-t", "cu-n-t-owner", null);
            row(ctx, 733_002L, "cu-n", "cu-n-s-owner", 733_001L);
            row(ctx, 733_003L, "cu-n-ps", "cu-n-ps-owner", 733_002L);
            return null;
        });
        repo.deleteSupersededSourceById(TENANT, "cu-n", 733_002L);
        assertThat(exists(733_002L)).isFalse();
        assertThat(exists(733_003L)).as("its predecessor goes with it").isFalse();
        assertThat(exists(733_001L)).as("the target stays").isTrue();
    }

    @Test
    void anUnknownIdIsRefused_andALiveRowOfAnotherLabelIsRefused() {
        world(734_000L, "cu-rf");
        assertThatThrownBy(() -> repo.deleteSupersededSourceById(TENANT, "cu-rf", 734_999L)).isInstanceOf(dev.nexus.service.db.UnknownCollectionIdException.class);
        assertThatThrownBy(() -> repo.deleteSupersededSourceById(TENANT, "cu-rf", 734_001L)).as("the target's id under the source's label").isInstanceOf(dev.nexus.service.db.CollectionIdMismatchException.class);
        assertThat(exists(734_002L) && exists(734_004L)).as("nothing was deleted").isTrue();
    }

    @Test
    void theRunnersSourceExistenceReadIsByTheId_notTheLabel() {
        world(735_000L, "cu-ex");
        assertThat(repo.collectionIdRegistered(TENANT, 735_002L)).as("the retired source is registered").isTrue();
        repo.deleteSupersededSourceById(TENANT, "cu-ex", 735_002L);
        assertThat(repo.collectionIdRegistered(TENANT, 735_002L)).as("the source is gone").isFalse();
        assertThat(repo.getCollection(TENANT, "cu-ex")).as("while a read by the label still finds the live row that reused it: the reason the runner reads by the id").isNotNull();
    }
}
