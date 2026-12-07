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
import org.junit.jupiter.api.Assumptions;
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


    /**
     * The cutover's delete of its retired source, by the id the job stores: this tree's {@code deleteSupersededSourceById}, or A5's {@code deleteJobSourceById} once A5 has merged and replaced it. Found by
     * reflection so the class compiles, and means the same, on both trees: nothing here changes at the merge.
     */
    private void cutoverDelete(String label, long sourceId) {
        java.lang.reflect.Method m = a5Delete();
        if (m == null) {
            m = deleteMethod("deleteSupersededSourceById");
        }
        try {
            m.invoke(repo, TENANT, label, sourceId);
        } catch (java.lang.reflect.InvocationTargetException e) {
            if (e.getCause() instanceof RuntimeException re) throw re;
            throw new IllegalStateException(e.getCause());
        } catch (IllegalAccessException e) {
            throw new IllegalStateException(e);
        }
    }

    private static java.lang.reflect.Method deleteMethod(String name) {
        try {
            return CatalogRepository.class.getMethod(name, String.class, String.class, long.class);
        } catch (NoSuchMethodException e) {
            return null;
        }
    }

    private static java.lang.reflect.Method a5Delete() {
        return deleteMethod("deleteJobSourceById");
    }

    private void quarantineRegistration(long id, String name) {
        env.su(ctx -> {
            ctx.insertInto(CATALOG_COLLECTIONS)
                .set(CATALOG_COLLECTIONS.TENANT_ID, TENANT).set(CATALOG_COLLECTIONS.COLLECTION_ID, id).set(CATALOG_COLLECTIONS.NAME, name)
                .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "knowledge").set(CATALOG_COLLECTIONS.OWNER_ID, name + "-owner")
                .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, MODEL).set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
                .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "quarantine").execute();
            return null;
        });
    }

    /** A quarantined chunk in collection {@code quarantineId}, tagged as the engine tags one: the origin's label and its registry id. */
    private void quarantinedChunk(long quarantineId, String hex, String originLabel, long originId) {
        env.su(ctx -> ctx.insertInto(CHUNKS)
            .set(CHUNKS.TENANT_ID, TENANT).set(CHUNKS.CHASH, dev.nexus.service.db.Chash.fromHex(hex).toBytes()).set(CHUNKS.EMBEDDING_MODEL, MODEL)
            .set(CHUNKS.COLLECTION_ID, quarantineId).set(CHUNKS.CHUNK_TEXT, "quarantined " + hex)
            .set(CHUNKS.EMBEDDING_768, dev.nexus.service.jooq.binding.Vector.of(new float[768]))
            .set(CHUNKS.METADATA, org.jooq.JSONB.jsonb("{\"origin_collection\":\"" + originLabel + "\",\"origin_collection_id\":" + originId + "}"))
            .execute());
    }

    private int aspectTasksNaming(String label) {
        return env.scope.withTenant(TENANT, ctx -> dev.nexus.service.db.AspectTaskRefs.countNaming(ctx, TENANT, label));
    }

    @Test
    void theDeleteByTheSourcesIdRemovesTheSourceAndItsOwnPredecessorsOnly() {
        world(731_000L, "cu-id");
        cutoverDelete("cu-id", 731_002L);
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
        cutoverDelete("cu-n", 733_002L);
        assertThat(exists(733_002L)).isFalse();
        assertThat(exists(733_003L)).as("its predecessor goes with it").isFalse();
        assertThat(exists(733_001L)).as("the target stays").isTrue();
    }

    @Test
    void anUnknownIdIsRefused_andALiveRowOfAnotherLabelIsRefused() {
        world(734_000L, "cu-rf");
        assertThatThrownBy(() -> cutoverDelete("cu-rf", 734_999L)).isInstanceOf(dev.nexus.service.db.UnknownCollectionIdException.class);
        assertThatThrownBy(() -> cutoverDelete("cu-rf", 734_001L)).as("the target's id under the source's label").isInstanceOf(dev.nexus.service.db.CollectionIdMismatchException.class);
        assertThat(exists(734_002L) && exists(734_004L)).as("nothing was deleted").isTrue();
    }

    @Test
    void theRunnersSourceExistenceReadIsByTheId_notTheLabel() {
        world(735_000L, "cu-ex");
        assertThat(repo.collectionIdRegistered(TENANT, 735_002L)).as("the retired source is registered").isTrue();
        cutoverDelete("cu-ex", 735_002L);
        assertThat(repo.collectionIdRegistered(TENANT, 735_002L)).as("the source is gone").isFalse();
        assertThat(repo.getCollection(TENANT, "cu-ex")).as("while a read by the label still finds the live row that reused it: the reason the runner reads by the id").isNotNull();
    }

    @Test
    void aDeleteThatTakesARetiredRowRefusesALiveOne() {
        world(736_000L, "cu-lv");
        assertThatThrownBy(() -> cutoverDelete("cu-lv", 736_004L)).as("the live row that reused the label: this delete is for a retired row and nothing else")
            .isInstanceOf(IllegalStateException.class).hasMessageContaining("not superseded");
        assertThat(exists(736_004L) && exists(736_002L)).as("nothing was deleted").isTrue();
        assertThat(chunks(736_004L)).isEqualTo(1);
    }

    /**
     * Needs A5 (RDR-229 P4.1 A5, {@code deleteJobSourceById}): its quarantine delete is by the origin's id and it leaves what only the label finds when another row holds it. Skipped, with its reason, on a tree without
     * A5; the merge turns it on. The source and the live row that reused its label both have tagged quarantine rows in {@code quarantine-<label>} and a queued aspect task names the label: the cutover removes
     * the source's tagged rows, and leaves the holder's rows and the task (which names the label and cannot be told apart, so it is the holder's).
     */
    @Test
    void theCutoverDeleteTakesTheSourcesTaggedQuarantineRowsAndLeavesTheNewHoldersAndTheQueuedTaskOfTheSharedLabel() {
        Assumptions.assumeTrue(a5Delete() != null, "needs A5's deleteJobSourceById (quarantine and aspect tasks by origin id); skipped until A5 merges");
        world(737_000L, "cu-qa");
        quarantineRegistration(737_006L, "quarantine-cu-qa");
        quarantinedChunk(737_006L, "c3".repeat(32), "cu-qa", 737_002L);   // the source's
        quarantinedChunk(737_006L, "d4".repeat(32), "cu-qa", 737_004L);   // the holder's
        var tuples = new dev.nexus.service.db.TupleRepository(env.scope,
            dev.nexus.service.tuples.TemplateRegistry.loadAtBoot(null, null, dev.nexus.service.NexusService.SWEEP_INTERVAL_HOURS * 3600L));
        tuples.out(TENANT, "aspects", java.util.Map.of("queue", "aspects"), java.util.Map.of(),
            "{\"collection\":\"cu-qa\",\"source_path\":\"p/t.md\",\"doc_id\":\"t-qa\",\"content_hash\":\"h\"}", "t-qa", null);
        assertThat(aspectTasksNaming("cu-qa")).as("setup: one task names the label").isEqualTo(1);
        assertThat(chunks(737_006L)).as("setup: two tagged rows").isEqualTo(2);

        cutoverDelete("cu-qa", 737_002L);

        assertThat(exists(737_002L)).as("the source is gone").isFalse();
        assertThat(chunks(737_006L)).as("one tagged row is left: the holder's").isEqualTo(1);
        boolean holders = env.su(ctx -> ctx.fetchExists(CHUNKS, CHUNKS.TENANT_ID.eq(TENANT).and(CHUNKS.COLLECTION_ID.eq(737_006L)),
            CHUNKS.CHASH.eq(dev.nexus.service.db.Chash.fromHex("d4".repeat(32)).toBytes())));
        assertThat(holders).as("and it is the holder's").isTrue();
        assertThat(exists(737_004L) && chunks(737_004L) == 1).as("the holder and its chunk are untouched").isTrue();
        assertThat(aspectTasksNaming("cu-qa")).as("the queued task of the shared label is left for the holder").isEqualTo(1);
    }
}
