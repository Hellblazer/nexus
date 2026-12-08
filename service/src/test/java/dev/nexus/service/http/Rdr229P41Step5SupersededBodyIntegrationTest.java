// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PostDropWriterEnv;
import dev.nexus.service.db.CollectionRegistry;
import dev.nexus.service.db.CollectionRow;
import dev.nexus.service.db.CollectionSuccessor;
import org.jooq.DSLContext;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.util.Optional;

/**
 * RDR-229 P4.1 step 5, Phase F (nexus-p2m1x.35; marlowe's gap (b), the plan's L6): the 409 body of a retired collection on the store step 5 leaves
 * (POST5: {@code superseded_by} gone, a tombstone and a live row may share tenant, label and model). {@link CollectionSupersededBodyTest} pins the
 * bytes on the builder alone; here the inputs the production {@link CollectionSelectorFilter.Rows} hands the builder are read from a real POST5 store,
 * so the successor's id and label are found by id and the body is the released one.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41Step5SupersededBodyIntegrationTest {

    private static final String TENANT = "step5-409";
    private static final String MODEL = "minilm-l6-v2-384";

    private PostDropWriterEnv env;
    private CollectionSelectorFilter.Rows rows;

    @BeforeAll
    void start() throws Exception {
        env = PostDropWriterEnv.start();
        rows = CollectionSelectorFilter.registryRows(CollectionRegistry.shared(), env.scope);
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

    /** What the filter sends for the retired row {@code id}: the row and the successor read from the store, through the builder. */
    private String bodyOf(long id) {
        CollectionRegistry.evictAll();
        CollectionRow retired = rows.byId(TENANT, id);
        assertThat(retired.isSuperseded()).as("setup: %d is retired", id).isTrue();
        return CollectionSupersededBody.of(id, retired.label(), rows.successorOf(TENANT, id));
    }

    private static String withSuccessor(long id, String label, long successorId, String successorLabel) {
        return "{\"error\":\"collection_superseded\",\"reason\":\"collection_superseded\","
            + "\"message\":\"collection_id " + id + " ('" + label + "') was superseded by '" + successorLabel + "' (collection_id " + successorId
            + "), so a request that names it is refused\","
            + "\"collection\":\"" + label + "\",\"collection_id\":" + id + ",\"superseded_by\":\"" + successorLabel + "\",\"successor_collection_id\":" + successorId + "}";
    }

    @Test
    void theStoreIsPost5_thereIsNoTextColumnToReadTheSuccessorFrom() {
        boolean column = env.su(ctx -> ctx.fetchExists(DSL.selectOne().from(DSL.table(DSL.name("information_schema", "columns")))
            .where(DSL.field(DSL.name("table_name"), String.class).eq("catalog_collections"))
            .and(DSL.field(DSL.name("column_name"), String.class).eq("superseded_by"))));
        assertThat(column).as("setup: superseded_by is gone").isFalse();
    }

    @Test
    void aTombstoneNamingALiveSuccessorSendsTheReleasedBody_withTheSuccessorFoundById() {
        env.su(ctx -> {
            row(ctx, 410_001L, "s409-new", "s409-a-new", null);
            row(ctx, 410_002L, "s409-old", "s409-a-old", 410_001L);
            return null;
        });
        assertThat(bodyOf(410_002L)).isEqualTo(withSuccessor(410_002L, "s409-old", 410_001L, "s409-new"));
    }

    @Test
    void aLabelAnotherRowBears_doesNotMoveTheSuccessor_andARenameShowsInTheBody() {
        env.su(ctx -> {
            row(ctx, 411_001L, "s409-b-new", "s409-b-new-owner", null);
            row(ctx, 411_002L, "s409-b-old", "s409-b-old-owner", 411_001L);
            // D17: another live collection now bears the tombstone's own label; the tombstone still names its successor by id
            row(ctx, 411_003L, "s409-b-old", "s409-b-reuse-owner", null);
            return null;
        });
        assertThat(bodyOf(411_002L)).as("the label of the retired row is its own, and the successor is the row its id names")
            .isEqualTo(withSuccessor(411_002L, "s409-b-old", 411_001L, "s409-b-new"));
        env.su(ctx -> ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.NAME, "s409-b-renamed")
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(411_001L)).execute());
        assertThat(bodyOf(411_002L)).as("the successor's CURRENT label, read by its id")
            .isEqualTo(withSuccessor(411_002L, "s409-b-old", 411_001L, "s409-b-renamed"));
    }

    @Test
    void aTombstoneThatNamesItself_sendsTheRetiredNoSuccessorBody_evenWhenAnotherRowBearsItsLabel() {
        env.su(ctx -> {
            row(ctx, 412_001L, "s409-c-old", "s409-c-old-owner", 412_001L);   // the delete of a successor leaves the row naming its own id
            row(ctx, 412_002L, "s409-c-old", "s409-c-reuse-owner", null);
            return null;
        });
        Optional<CollectionSuccessor.Successor> successor = rows.successorOf(TENANT, 412_001L);
        assertThat(successor).as("a label another live row bears is not a successor of a self-naming tombstone").isEmpty();
        assertThat(bodyOf(412_001L)).isEqualTo(
            "{\"error\":\"collection_superseded\",\"reason\":\"retired_no_successor\","
                + "\"message\":\"collection_id 412001 ('s409-c-old') is retired and names no live successor, so a request that names it is refused\","
                + "\"collection\":\"s409-c-old\",\"collection_id\":412001}");
    }
}
