// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.nexus.service.AtomicWriteTestBase;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.datamove.CompletionCheck;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.exception.DataAccessException;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestMethodOrder;

import java.sql.Connection;
import java.util.function.Function;

/**
 * RDR-229 P4.1 A3b (nexus-p2m1x.35): {@link RegistryIdOnly#now}, the one answer every writer of {@code catalog_collections.superseded_by} asks. On a
 * head-schema store the column is present, so the answer is false in every state of the latch row and the registry CHECK; the tests run in order: no
 * latch row; the latch row with the CHECK still there (the CHECK ties the two columns, so an id-only tombstone write is refused 23514); the CHECK gone
 * (the state a hand downstep leaves, still false). That the answer is true when the column is gone is {@link RegistryIdOnlyPostDropTest}'s.
 */
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class RegistryIdOnlyTest extends AtomicWriteTestBase {

    private static final String MODEL = "minilm-l6-v2-384";

    @BeforeAll
    void forget() {
        RegistryIdOnly.forgetForTests();
    }

    private <T> T su(Function<DSLContext, T> body) throws Exception {
        try (Connection c = pg.createConnection("")) {
            c.setAutoCommit(true);
            return body.apply(DSL.using(c, SQLDialect.POSTGRES));
        }
    }

    private boolean now() {
        return tenantScope.withTenant(TENANT, RegistryIdOnly::now);
    }

    @Test
    @Order(1)
    void withNoLatchRowItIsFalse() throws Exception {
        assertThat(now()).as("column present, no latch row").isFalse();
    }

    @Test
    @Order(2)
    void withTheLatchRowAndTheCheckStillThereItIsFalse_becauseTheCheckRefusesAnIdOnlyTombstone() throws Exception {
        su(ctx -> {
            CompletionCheck.insertLatch(ctx, CompletionCheck.GATE3, "test-engine", false);
            return null;
        });
        assertThat(now()).as("latch row present, CHECK present").isFalse();

        // why the CHECK matters to a writer that skipped the text: the CHECK is (superseded_by = '') = (superseded_by_id IS NULL)
        long live = su(ctx -> {
            ctx.insertInto(CATALOG_COLLECTIONS)
                .set(CATALOG_COLLECTIONS.TENANT_ID, TENANT).set(CATALOG_COLLECTIONS.NAME, "knowledge__idonly-a__" + MODEL + "__v1")
                .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "knowledge").set(CATALOG_COLLECTIONS.OWNER_ID, "idonly-owner")
                .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, MODEL).set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
                .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "live").execute();
            return ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq("knowledge__idonly-a__" + MODEL + "__v1"))
                .fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID);
        });
        assertThatThrownBy(() -> su(ctx -> ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, live)
            .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(live)).execute()))
            .hasRootCauseInstanceOf(java.sql.SQLException.class)
            .satisfies(e -> assertThat(((DataAccessException) e).sqlState()).isEqualTo("23514"));
    }

    @Test
    @Order(3)
    void withTheCheckGoneAndTheColumnStillThere_itIsFalse_withTheLatchRowOrWithout() throws Exception {
        // a hand downstep (or step 5 stopped before the column drop) leaves exactly this store: the CHECK gone, the column still read by the readers
        try (Connection c = pg.createConnection("")) {
            PgContainerHelper.dropConstraint(c, CATALOG_COLLECTIONS, CompletionCheck.SUPERSEDED_BY_CHECK);
        }
        assertThat(now()).as("latch row present, CHECK gone, column present: a writer must still write the text").isFalse();

        su(ctx -> ctx.deleteFrom(DSL.table(DSL.name("nexus", "rdr229_gate_latch"))).execute());
        assertThat(now()).as("no latch row, CHECK gone, column present").isFalse();

        su(ctx -> {
            CompletionCheck.insertLatch(ctx, CompletionCheck.GATE3, "test-engine", false);
            return null;
        });
        assertThat(now()).as("latch row back, CHECK gone, column present").isFalse();
    }
}
