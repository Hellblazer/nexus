// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.vectors.Rdr229ChunksFk;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.sql.ResultSet;
import java.sql.Statement;

/**
 * RDR-229 P4.1 step 5, Phase F fix round 1 (nexus-p2m1x.35; marlowe's item 2): the registry statements the chunk foreign key's leaf validation moves and adoption move carry
 * ({@link Rdr229ChunksFk#REGISTRY_TEMPLATE} and {@link Rdr229ChunksFk#REGISTRY_VERIFICATION}, registered over {@code nexus.catalog_collections}) read {@code t.superseded_by}, the column
 * vectors-095 drops. In the normal chain no such move is open once step 5 applies (gate 3 needs the composite validated, and step 5 needs the drop move, which needs gate 3), but an
 * operator who re-arms a completed leaf or adoption move after step 5 runs these texts, and a text that names the column fails 42703 on every attempt. The texts therefore read the column
 * through {@code to_jsonb(t)}, which is NULL where the column is gone: before step 5 they stamp a tombstone as they always did, after it they find nothing to do and no error.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41Step5LeafMoveTextsIntegrationTest {

    private static final String TENANT = "step5-leaf-texts";

    private PostgreSQLContainer<?> pgBefore;
    private PostgreSQLContainer<?> pgAfter;
    private Connection before;
    private Connection after;

    @BeforeAll
    void boot() throws Exception {
        pgBefore = BootedSchema.startContainer();
        before = pgBefore.createConnection("");
        P41Step5Support.bootRealPost2(before);   // the drop move has run, step 5 has not: superseded_by is still a column
        DSLContext b = DSL.using(before, SQLDialect.POSTGRES);
        b.alterTable(DSL.table(DSL.name("nexus", "catalog_collections"))).dropConstraintIfExists(DSL.name("catalog_collections_superseded_by_id_check")).execute();

        pgAfter = BootedSchema.startContainer();
        after = pgAfter.createConnection("");
        P41Step5Support.bootRealPost2(after);
        P41Step5Support.migrate(after);   // step 4 and step 5 apply at this boot
    }

    @AfterAll
    void stop() throws Exception {
        if (before != null) before.close();
        if (after != null) after.close();
        if (pgBefore != null) pgBefore.stop();
        if (pgAfter != null) pgAfter.stop();
    }

    /** What the data move worker runs: the driving table with alias t, and any chunking clause. */
    private static String template() {
        return Rdr229ChunksFk.REGISTRY_TEMPLATE.replace("<driving_table>", "nexus.catalog_collections t").replace("<chunking_clause>", "t.tenant_id IS NOT NULL");
    }

    /** The verification with its one bind (the tenant, NULL for the table-wide run) written as NULL. */
    private static String verification() {
        return Rdr229ChunksFk.REGISTRY_VERIFICATION.replace("$1", "NULL::text");
    }

    private static int update(Connection c, String sql) throws Exception {
        try (Statement s = c.createStatement()) {
            return s.executeUpdate(sql);
        }
    }

    private static boolean hasRow(Connection c, String sql) throws Exception {
        try (Statement s = c.createStatement(); ResultSet rs = s.executeQuery(sql)) {
            return rs.next();
        }
    }

    private static void registry(DSLContext ctx, long id, String name, String owner, String supersededBy) {
        var insert = ctx.insertInto(CATALOG_COLLECTIONS)
            .set(CATALOG_COLLECTIONS.TENANT_ID, TENANT).set(CATALOG_COLLECTIONS.COLLECTION_ID, id).set(CATALOG_COLLECTIONS.NAME, name)
            .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "knowledge").set(CATALOG_COLLECTIONS.OWNER_ID, owner)
            .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, "bge-base-en-v15-768").set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
            .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "live");
        if (supersededBy != null) insert.set(CATALOG_COLLECTIONS.SUPERSEDED_BY, supersededBy);
        insert.execute();
    }

    @Test
    void afterStep5_theTemplateAndTheVerificationRunWithNo42703_andFindNothingToStamp() throws Exception {
        assertThat(hasRow(after, "SELECT 1 FROM information_schema.columns WHERE table_schema = 'nexus' AND table_name = 'catalog_collections' AND column_name = 'superseded_by'"))
            .as("setup: vectors-095 has dropped superseded_by").isFalse();
        assertThat(update(after, template())).as("the template runs and stamps nothing").isZero();
        assertThat(hasRow(after, verification())).as("the verification runs and finds no row to stamp").isFalse();
    }

    @Test
    void beforeStep5_theTemplateStillStampsATombstoneAndTheVerificationSeesItUntilThen() throws Exception {
        DSLContext b = DSL.using(before, SQLDialect.POSTGRES);
        registry(b, 880_001L, "leaf-text-live", "leaf-text-live-owner", null);
        registry(b, 880_002L, "leaf-text-old", "leaf-text-old-owner", "leaf-text-live");   // superseded_by set, superseded_by_id NULL: the rows the stamp exists for
        assertThat(hasRow(before, verification())).as("a row waits for the stamp").isTrue();
        assertThat(update(before, template())).as("the template stamps the tombstone").isEqualTo(1);
        Long stamped = b.select(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(880_002L)).fetchOne(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID);
        assertThat(stamped).as("the successor's id, found by the text").isEqualTo(880_001L);
        assertThat(hasRow(before, verification())).as("and nothing waits afterwards").isFalse();
    }
}
