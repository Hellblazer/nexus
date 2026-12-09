// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.PgContainerHelper;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.sql.SQLException;
import java.util.List;

/**
 * RDR-229 P4.1 step 5, Phase F fix round (nexus-p2m1x.35; bob's S1): the {@code <rollback>} of {@code vectors-095}, run as written, on the store step 5 leaves.
 * <ul>
 *   <li>No label has been reused: it re-adds {@code superseded_by} filled from {@code superseded_by_id} (a tombstone names its successor's label, a live row is empty), and puts the name
 *       key, the name-model UNIQUE and the id CHECK back. Before it, a re-added empty column read every tombstone as live.</li>
 *   <li>A label is held by more than one row (a reuse happened): it refuses with SQLSTATE 55000 and changes nothing; from there the way back is the point-in-time restore taken before step 5.</li>
 * </ul>
 * The 44 dropped functions are not restored by it (design step 5, "Rollback").
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41Step5RollbackIntegrationTest {

    private static final String TENANT = "step5-rollback";
    private static final String MODEL = "bge-base-en-v15-768";

    private PostgreSQLContainer<?> pgClean;
    private PostgreSQLContainer<?> pgReused;
    private Connection clean;
    private Connection reused;

    @BeforeAll
    void boot() throws Exception {
        pgClean = BootedSchema.startContainer();
        clean = pgClean.createConnection("");
        P41Step5Support.bootRealPost2(clean);
        P41Step5Support.migrate(clean);
        pgReused = BootedSchema.startContainer();
        reused = pgReused.createConnection("");
        P41Step5Support.bootRealPost2(reused);
        P41Step5Support.migrate(reused);
    }

    @AfterAll
    void stop() throws Exception {
        if (clean != null) clean.close();
        if (reused != null) reused.close();
        if (pgClean != null) pgClean.stop();
        if (pgReused != null) pgReused.stop();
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

    /** The product changeset's own {@code <rollback>}, replayed verbatim (PgContainerHelper.replayChangesetRollback: no SQL text in this file). */
    private static void runRollback(Connection c) throws Exception {
        PgContainerHelper.replayChangesetRollback(c, "db/changelog/vectors-095-rdr229-p41-step5-registry.xml", P41Step5Support.STEP5_ID);
    }

    private static boolean hasColumn(DSLContext ctx) {
        return PgCatalogProbes.columnExists(ctx, "nexus", "catalog_collections", "superseded_by");
    }

    private static String keyDefinition(DSLContext ctx, String conname) {
        return PgCatalogProbes.constraintDefinitionsIn(ctx, List.of("nexus")).stream()
            .filter(c -> c.table().equals("catalog_collections") && c.conname().equals(conname)).map(PgCatalogProbes.ConstraintDefinition::definition).findFirst().orElse(null);
    }

    @Test
    void withNoLabelReused_theColumnComesBackFilledAndTheNameKeysAreRestored() throws Exception {
        DSLContext ctx = DSL.using(clean, SQLDialect.POSTGRES);
        row(ctx, 870_001L, "rb-live", "rb-live-owner", null);
        row(ctx, 870_002L, "rb-old", "rb-old-owner", 870_001L);
        row(ctx, 870_003L, "rb-self", "rb-self-owner", 870_003L);   // a tombstone that names no successor: its own id
        assertThat(hasColumn(ctx)).as("setup: step 5 has applied").isFalse();

        runRollback(clean);

        assertThat(hasColumn(ctx)).as("superseded_by is back").isTrue();
        var text = ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID, CATALOG_COLLECTIONS.SUPERSEDED_BY).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).orderBy(CATALOG_COLLECTIONS.COLLECTION_ID).fetch();
        assertThat(text.getValues(CATALOG_COLLECTIONS.SUPERSEDED_BY)).as("live empty; a tombstone names its successor's label; a self-naming one is not read as live")
            .containsExactly("", "rb-live", "rb-self");
        assertThat(keyDefinition(ctx, "catalog_collections_pk")).isEqualTo("PRIMARY KEY (tenant_id, name)");
        assertThat(keyDefinition(ctx, "catalog_collections_tenant_name_model_uq")).isEqualTo("UNIQUE (tenant_id, name, embedding_model)");
        assertThat(keyDefinition(ctx, "catalog_collections_superseded_by_id_check")).as("the CHECK is back and holds").startsWith("CHECK");
    }

    @Test
    void onceALabelIsReused_theRollbackRefuses55000_andChangesNothing() throws Exception {
        DSLContext ctx = DSL.using(reused, SQLDialect.POSTGRES);
        row(ctx, 871_001L, "rb2-live", "rb2-live-owner", null);
        row(ctx, 871_002L, "rb2-old", "rb2-old-owner", 871_001L);
        row(ctx, 871_003L, "rb2-old", "rb2-reuse-owner", null);   // D17: the label of a tombstone, taken again by a live row
        assertThatThrownBy(() -> runRollback(reused)).isInstanceOf(SQLException.class)
            .satisfies(e -> assertThat(((SQLException) e).getSQLState()).as("the refusal's SQLSTATE").isEqualTo("55000"))
            .hasMessageContaining("rollback refused");
        assertThat(hasColumn(ctx)).as("nothing changed: still no superseded_by").isFalse();
        assertThat(keyDefinition(ctx, "catalog_collections_pk")).isEqualTo("PRIMARY KEY (tenant_id, collection_id)");
    }
}
