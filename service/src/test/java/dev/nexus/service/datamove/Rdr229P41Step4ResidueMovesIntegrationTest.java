// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;
import static org.assertj.core.api.Assertions.assertThat;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.DmlUtilsTestFixtures;
import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import dev.nexus.service.db.DmlUtilsInstaller;
import dev.nexus.service.db.SchemaMigrator;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.TestMethodOrder;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.time.OffsetDateTime;

/**
 * RDR-229 P4.1 step 4 (nexus-p2m1x.35, E review round): the catalog-052 residue moves ({@code rdr229-p31-residue-*}) name {@code physical_collection} and {@code collection} in their
 * templates, so one that runs after the drop gets 42703. The changesets of the three tables they touch wait while any of them is incomplete (CompletionCheck's rule: complete, or
 * superseded by a complete move): with an incomplete head the migrator applies the other tables' changesets and leaves those three (their columns stay); a superseded head does not
 * hold them but an open satellite still does; once every residue move is complete or superseded, the next boot drops them.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class Rdr229P41Step4ResidueMovesIntegrationTest {

    private static final String HEAD = "rdr229-p31-residue-catalog-documents";
    private static final String SATELLITE = "rdr229-p31-residue-document-aspects";

    PostgreSQLContainer<?> pg;
    Connection su;
    DSLContext ctx;

    @BeforeAll
    void boot() throws Exception {
        pg = BootedSchema.startContainer();
        su = pg.createConnection("");
        Rdr229PostDropSchemaFixture.bootPreDropStore(su);
        P41RealDrop.apply(su);
        Rdr229PostDropSchemaFixture.applyShapeOnly(Shape.POST2, su);
        ctx = DSL.using(su, SQLDialect.POSTGRES);
        plant("rdr229-p41-drop", OffsetDateTime.now());
        // the fresh store registered the residue move and completed it over its empty table; an install with residue rows still has it open
        int reopened = ctx.update(DATA_MOVES).setNull(DATA_MOVES.COMPLETED_AT).where(DATA_MOVES.LABEL.eq(HEAD)).execute();
        assertThat(reopened).as("non-vacuity: the store registers " + HEAD).isEqualTo(1);
    }

    @AfterAll
    void stop() throws Exception {
        if (su != null) su.close();
        if (pg != null) pg.stop();
    }

    @Test
    @Order(1)
    void anIncompleteResidueMoveHoldsBackTheThreeTablesItsTemplatesName() throws Exception {
        migrate();
        for (String[] t : new String[][] {{"catalog_documents", "physical_collection"}, {"document_aspects", "collection"}, {"document_highlights", "collection"}}) {
            assertThat(PgCatalogProbes.columnExists(ctx, "nexus", t[0], t[1])).as("%s.%s waits for the residue move", t[0], t[1]).isTrue();
        }
        // non-vacuity: the migrator ran and applied the changesets that name no residue table
        for (String[] t : new String[][] {{"topics", "collection"}, {"taxonomy_meta", "collection"}, {"taxonomy_centroids", "collection"}, {"reembed_jobs", "source_collection"}}) {
            assertThat(PgCatalogProbes.columnExists(ctx, "nexus", t[0], t[1])).as("%s.%s is dropped", t[0], t[1]).isFalse();
        }
    }

    @Test
    @Order(2)
    void aSupersededHeadDoesNotHoldThemButAnIncompleteSatelliteStill() throws Exception {
        // the head is superseded by a completed move, as CompletionCheck reads it; a satellite (the aspects move) is open
        plantSuperseding("rdr229-p31-residue-replacement-head", HEAD);
        int reopened = ctx.update(DATA_MOVES).setNull(DATA_MOVES.COMPLETED_AT).where(DATA_MOVES.LABEL.eq(SATELLITE)).execute();
        assertThat(reopened).as("non-vacuity: the store registers " + SATELLITE).isEqualTo(1);
        migrate();
        for (String[] t : new String[][] {{"catalog_documents", "physical_collection"}, {"document_aspects", "collection"}, {"document_highlights", "collection"}}) {
            assertThat(PgCatalogProbes.columnExists(ctx, "nexus", t[0], t[1])).as("%s.%s still waits: the satellite is open", t[0], t[1]).isTrue();
        }
    }

    @Test
    @Order(3)
    void onceEveryResidueMoveIsCompleteOrSupersededByACompleteOneTheNextBootDropsThem() throws Exception {
        plantSuperseding("rdr229-p31-residue-replacement-satellite", SATELLITE);
        migrate();
        for (String[] t : new String[][] {{"catalog_documents", "physical_collection"}, {"document_aspects", "collection"}, {"document_highlights", "collection"}}) {
            assertThat(PgCatalogProbes.columnExists(ctx, "nexus", t[0], t[1])).as("%s.%s is dropped once every residue move is complete or superseded", t[0], t[1]).isFalse();
        }
    }

    private void plantSuperseding(String label, String supersedes) {
        ctx.insertInto(DATA_MOVES).set(DATA_MOVES.LABEL, label).set(DATA_MOVES.TEMPLATE, "the template text of a move")
            .set(DATA_MOVES.DRIVING_SCHEMA, "nexus").set(DATA_MOVES.DRIVING_TABLE, "chunks").set(DATA_MOVES.CHUNK_SIZE, 1000)
            .set(DATA_MOVES.SLEEP_MS, 50).set(DATA_MOVES.STATEMENT_TIMEOUT_MS, 1400)
            .set(DATA_MOVES.VERIFICATION, "the verification query of a move").set(DATA_MOVES.CHANGESET_ID, "engine:" + label + ":test")
            .set(DATA_MOVES.SUPERSEDES, supersedes).set(DATA_MOVES.COMPLETED_AT, OffsetDateTime.now()).execute();
    }

    private void plant(String label, OffsetDateTime completedAt) {
        ctx.insertInto(DATA_MOVES).set(DATA_MOVES.LABEL, label).set(DATA_MOVES.TEMPLATE, "the template text of a move")
            .set(DATA_MOVES.DRIVING_SCHEMA, "nexus").set(DATA_MOVES.DRIVING_TABLE, "chunks").set(DATA_MOVES.CHUNK_SIZE, 1000)
            .set(DATA_MOVES.SLEEP_MS, 50).set(DATA_MOVES.STATEMENT_TIMEOUT_MS, 1400)
            .set(DATA_MOVES.VERIFICATION, "the verification query of a move").set(DATA_MOVES.CHANGESET_ID, "engine:" + label + ":test")
            .set(DATA_MOVES.COMPLETED_AT, completedAt).execute();
    }

    private void migrate() throws Exception {
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(su.getMetaData().getURL());
        cfg.setUsername(DmlUtilsTestFixtures.ADMIN);
        cfg.setPassword(DmlUtilsTestFixtures.ADMIN_PASSWORD);
        cfg.setMaximumPoolSize(1);
        try (var admin = new HikariDataSource(cfg)) {
            SchemaMigrator.migrate(admin, new DmlUtilsInstaller(true));
        }
    }
}
