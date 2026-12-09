// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.LatchedRename;
import dev.nexus.service.PostDropWriterEnv;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

/**
 * RDR-229 P4.1 A4 fix round 1 (review [54767] F2, nexus-p2m1x.35): the four callers of {@link CatalogIdStamps#keepSupersededId(boolean)}, each driven once
 * through its real repository verb on the real POST5 ({@link PostDropWriterEnv#startLatched}: {@code superseded_by} gone): {@code rederiveOwner} (reached from
 * {@code supersedeCollection}), {@code setCollectionAspectsEnabled}, and the two writes of {@code sweepGhostsAndMarkDormant} (mark dormant, promote live). Each
 * finishes without 42703 and changes the right row. {@code rederiveOwner}'s write is a no-op by value, so it is shown by the successor's {@code xmin}, which a
 * rewritten row changes.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41KeepSupersededIdCallersPostDropTest {

    private static final String MODEL = "minilm-l6-v2-384";

    private PostDropWriterEnv world;
    private CatalogRepository repo;
    private int seq;

    @BeforeAll
    void boot() throws Exception {
        world = PostDropWriterEnv.startLatched();
        repo = new CatalogRepository(world.scope, () -> true, LatchedRename.guard());
    }

    @AfterAll
    void stop() {
        if (world != null) {
            world.close();
        }
    }

    private String label(String tag) {
        return "knowledge__a4kc" + tag + (seq++) + "__" + MODEL + "__v1";
    }

    private Long successorOf(long id) {
        return world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)).fetchOne(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID));
    }

    private boolean aspectsEnabled(long id) {
        Boolean enabled = world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.ASPECTS_ENABLED).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)).fetchOne(CATALOG_COLLECTIONS.ASPECTS_ENABLED));
        return Boolean.TRUE.equals(enabled);
    }

    private String stateOf(long id) {
        return world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.LIFECYCLE_STATE).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)).fetchOne(CATALOG_COLLECTIONS.LIFECYCLE_STATE));
    }

    /** The row version's creating transaction: a rewrite of the row, even by the same values, changes it. */
    private String versionOf(long id) {
        return world.su(ctx -> ctx.select(org.jooq.impl.DSL.field(org.jooq.impl.DSL.name("xmin")).cast(String.class))
            .from(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)).fetchOne(0, String.class));
    }

    /** A catalog document that files under the collection: the content that keeps the sweep from deleting the row as a ghost. */
    private void content(String tenant, long collectionId, String tumbler) {
        world.su(ctx -> ctx.insertInto(CATALOG_DOCUMENTS)
            .set(CATALOG_DOCUMENTS.TENANT_ID, tenant).set(CATALOG_DOCUMENTS.TUMBLER, tumbler)
            .set(CATALOG_DOCUMENTS.TITLE, "a4kc " + tumbler).set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, collectionId)
            .execute());
    }

    @Test
    void supersedeCollection_runsRederiveOwnerOnTheSuccessor_andRetiresTheSourceById() {
        String tenant = "a4kc-supersede";
        long x = world.registry(tenant, label("x"), "kc-x-owner");
        long y = world.registry(tenant, label("y"), "kc-y-owner");
        String yName = world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.NAME).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(y)).fetchOne(CATALOG_COLLECTIONS.NAME));
        String xName = world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.NAME).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(x)).fetchOne(CATALOG_COLLECTIONS.NAME));
        String yBefore = versionOf(y);

        int n = repo.supersedeCollection(tenant, xName, yName, null);

        assertThat(n).isEqualTo(1);
        assertThat(successorOf(x)).as("x is retired to y by id").isEqualTo(y);
        assertThat(successorOf(y)).as("y stays live").isNull();
        assertThat(versionOf(y)).as("rederiveOwner rewrote the successor's row (a no-op write by value)").isNotEqualTo(yBefore);
    }

    @Test
    void setCollectionAspectsEnabled_changesTheFlagOfTheOneRow_andLeavesItLive() {
        String tenant = "a4kc-aspects";
        long id = world.registry(tenant, label("a"), "kc-a-owner");
        long other = world.registry(tenant, label("o"), "kc-o-owner");
        String name = world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.NAME).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)).fetchOne(CATALOG_COLLECTIONS.NAME));

        int n = repo.setCollectionAspectsEnabled(tenant, name, true);

        assertThat(n).isEqualTo(1);
        assertThat(aspectsEnabled(id)).isTrue();
        assertThat(aspectsEnabled(other)).as("the other row is untouched").isFalse();
        assertThat(successorOf(id)).as("still live").isNull();
    }

    @Test
    void sweepGhostsAndMarkDormant_marksALiveRowThatHoldsContentButNoVectorsDormant() {
        String tenant = "a4kc-dormant";
        long id = world.registry(tenant, label("d"), "kc-d-owner");
        content(tenant, id, "1.1.1");

        var result = repo.sweepGhostsAndMarkDormant(tenant);

        assertThat(result.markedDormant()).as("the content kept the row from being a ghost").isEqualTo(1);
        assertThat(stateOf(id)).isEqualTo("dormant");
        assertThat(successorOf(id)).as("still live").isNull();
    }

    @Test
    void sweepGhostsAndMarkDormant_promotesADormantRowThatHoldsChunksBackToLive() {
        String tenant = "a4kc-promote";
        // a 768-wide model, so the chunk the fixture writes (768 floats) fits the partition's dimension check
        long id = world.collection(tenant, "knowledge__a4kcp" + (seq++) + "__bge-base-en-v15-768__v1");
        world.su(ctx -> ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "dormant")
            .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)).execute());
        content(tenant, id, "1.2.1");
        world.su(ctx -> {
            dev.nexus.service.PgContainerHelper.ensureTenantPartitions(ctx, tenant);
            return null;
        });
        world.chunk(tenant, id, "a4c0"+"0".repeat(56)+"c0de");

        repo.sweepGhostsAndMarkDormant(tenant);

        assertThat(stateOf(id)).as("the chunks bring a dormant row back").isEqualTo("live");
        assertThat(successorOf(id)).as("still live").isNull();
    }
}
