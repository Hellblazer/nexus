// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.VectorSeeds;
import dev.nexus.service.db.Chash;
import dev.nexus.service.db.CollectionIds;
import org.jooq.DSLContext;
import org.jooq.JSONB;
import org.jooq.SQLDialect;
import org.jooq.Table;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.time.OffsetDateTime;
import java.util.List;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35, fix round 2, review 54322 F2): the on_complete's recheck and the registration pass must agree on which name-predicate
 * indexes need an id twin. The pass counts VALID indexes only (an INVALID one, left by a failed {@code CREATE INDEX CONCURRENTLY}, serves no query and
 * goes with its column), so the recheck must not refuse on one either. Before the fix the pass registered the move and every completion attempt then
 * ended 55P03 "needs an operator" over an index the drop would have taken silently.
 *
 * <p>Its own class, not a method of {@link P41DropMoveIntegrationTest}, which sits at the test file size cap. The drop runs inside a transaction that
 * is rolled back, so the store is left as it was.
 */
class P41DropMoveInvalidTwinIntegrationTest {

    private static final String T = "p41i";
    private static final String M768 = "bge-base-en-v15-768";

    private PostgreSQLContainer<?> pg;
    private Connection su;
    private DSLContext ctx;

    @BeforeEach
    void boot() throws Exception {
        pg = BootedSchema.startContainer();
        su = pg.createConnection("");
        Rdr229PostDropSchemaFixture.bootPreDropStore(su);
        ctx = DSL.using(su, SQLDialect.POSTGRES);
    }

    @AfterEach
    void stop() throws Exception {
        if (su != null) {
            su.close();
        }
        if (pg != null) {
            pg.stop();
        }
    }

    @Test
    void anInvalidNamePredicateIndexWithNoIdTwinNeitherStopsThePassNorTheDrop() throws Exception {
        String c0 = "docs__p41-base__" + M768 + "__v1";
        PgContainerHelper.insertCollection(ctx, T, c0);
        long id = CollectionIds.require(ctx, T, c0);
        ctx.insertInto(CHUNKS).set(CHUNKS.TENANT_ID, T).set(CHUNKS.CHASH, Chash.ofText(c0 + "/held").toBytes()).set(CHUNKS.COLLECTION_ID, id)
            .set(CHUNKS.EMBEDDING_MODEL, PgContainerHelper.collectionModel(ctx, T, c0)).set(CHUNKS.CHUNK_TEXT, "held text")
            .set(VectorSeeds.chunkEmbedding(768), VectorSeeds.vec(768, 0.1f)).set(CHUNKS.METADATA, JSONB.valueOf("{}"))
            .set(CHUNKS.LAST_WRITTEN_AT, OffsetDateTime.now()).set(CHUNKS.COLLECTION, c0).execute();
        Table<?> leaf = leafOf();
        ctx.createIndex(DSL.name("pci_p41_invalid")).on(leaf, DSL.field(DSL.name("tenant_id")))
            .where(DSL.field(DSL.name("collection"), String.class).eq(c0)).execute();
        try {
            PgContainerHelper.markIndexInvalid(su, "nexus", "pci_p41_invalid");
            assertThat(PgCatalogProbes.indexIsValid(ctx, "pci_p41_invalid")).as("non-vacuity: the plant left it INVALID").isFalse();
            assertThat(P41DropConditions.evaluate(ctx, new P41DropPass.Builds(true, true), false, null).stream().map(P41DropPass.Refusal::cause))
                .as("the pass does not count an INVALID index (non-vacuity for the two sides agreeing)")
                .doesNotContain(P41DropPass.Cause.PCI_NAME_INDEX_WITHOUT_ID_TWIN);

            su.setAutoCommit(false);
            try {
                P41RealDrop.apply(su);   // throws 55P03 naming the index before the fix
                assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection")).as("the drop ran in this transaction").isFalse();
            } finally {
                su.rollback();
                su.setAutoCommit(true);
            }
            assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection")).as("rolled back: the name column is back").isTrue();
        } finally {
            PgContainerHelper.dropIndex(su, "nexus", "pci_p41_invalid");
        }
    }

    private Table<?> leafOf() {
        List<String> leaf = ctx.select(DSL.field(DSL.name("c", "relname"), String.class))
            .from(DSL.table(DSL.name("pg_catalog", "pg_class")).as("c"))
            .join(DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n")).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("c", "relnamespace"))))
            .where(DSL.field(DSL.name("n", "nspname"), String.class).eq("nexus"))
            .and(DSL.field(DSL.name("c", "relname"), String.class).like("chunks%"))
            .and(DSL.field(DSL.name("c", "relispartition"), Boolean.class))
            .and(DSL.field(DSL.name("c", "relkind"), String.class).eq("r"))
            .and(DSL.function("pg_get_expr", String.class, DSL.field(DSL.name("c", "relpartbound")), DSL.field(DSL.name("c", "oid")))
                .eq("FOR VALUES IN ('" + T + "')"))
            .and(DSL.field(DSL.name("c", "oid")).in(DSL.select(DSL.field(DSL.name("i", "inhrelid"))).from(DSL.table(DSL.name("pg_catalog", "pg_inherits")).as("i"))
                .join(DSL.table(DSL.name("pg_catalog", "pg_class")).as("p")).on(DSL.field(DSL.name("p", "oid")).eq(DSL.field(DSL.name("i", "inhparent"))))
                .where(DSL.function("pg_get_expr", String.class, DSL.field(DSL.name("p", "relpartbound")), DSL.field(DSL.name("p", "oid")))
                    .eq("FOR VALUES IN ('" + M768 + "')"))))
            .fetch(0, String.class);
        assertThat(leaf).as("the one tenant leaf of nexus.chunks for %s under the model %s", T, M768).hasSize(1);
        return DSL.table(DSL.name("nexus", leaf.get(0)));
    }
}
