// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static org.assertj.core.api.Assertions.assertThat;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.datamove.BootedSchema;
import dev.nexus.service.datamove.P41RealDrop;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture;
import dev.nexus.service.db.DmlUtilsInstaller;
import dev.nexus.service.db.SchemaMigrator;
import dev.nexus.service.db.TenantExport;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.time.OffsetDateTime;
import java.util.Set;
import java.util.TreeSet;

import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35): the store the REAL step 4 leaves, reusable by any test that must run against the post-step-4 catalog (the writer tests, the live-catalog census
 * test). The stamped pre-drop store, the drop move's real {@code on_complete} ({@link P41RealDrop}), the chunk-family shape (POST2), the completed drop move planted, then the real
 * {@link SchemaMigrator#migrate}, which applies the ten {@code rdr229-p41-step4-<table>} changesets (the queue's is recorded, not applied: the table is absent on the fixture).
 * The registry is as step 4 leaves it ({@code superseded_by} and the name key in place). {@link #shape} asserts the result: every step-4 name column is gone and every changeset is
 * recorded, since each is a CONTINUE changeset and a skipped one would leave its column and make a test on this store pass vacuously. The post-step-5 form is a later shape on the
 * same pattern (marlowe's F).
 */
public final class Rdr229RealStep4Store {

    private Rdr229RealStep4Store() { }

    /** A data-move container shaped to the store step 4 leaves; the caller stops it. */
    public static PostgreSQLContainer<?> start() throws Exception {
        PostgreSQLContainer<?> pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            shape(pg, su);
        } catch (Exception | Error e) {
            pg.stop();
            throw e;
        }
        return pg;
    }

    /** Shapes the database behind {@code su} (a superuser connection to a {@link BootedSchema#startContainer} container) as step 4 leaves it, and asserts it. */
    public static void shape(PostgreSQLContainer<?> pg, Connection su) throws Exception {
        su.setAutoCommit(true);
        Rdr229PostDropSchemaFixture.bootPreDropStore(su);
        P41RealDrop.apply(su);
        Rdr229PostDropSchemaFixture.applyShapeOnly(Rdr229PostDropSchemaFixture.Shape.POST2, su);
        DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
        ctx.insertInto(DATA_MOVES).set(DATA_MOVES.LABEL, "rdr229-p41-drop").set(DATA_MOVES.TEMPLATE, "the template text of a move")
            .set(DATA_MOVES.DRIVING_SCHEMA, "nexus").set(DATA_MOVES.DRIVING_TABLE, "chunks").set(DATA_MOVES.CHUNK_SIZE, 1000).set(DATA_MOVES.SLEEP_MS, 50)
            .set(DATA_MOVES.STATEMENT_TIMEOUT_MS, 1400).set(DATA_MOVES.VERIFICATION, "the verification query of a move")
            .set(DATA_MOVES.CHANGESET_ID, "engine:rdr229-p41-drop:test").set(DATA_MOVES.COMPLETED_AT, OffsetDateTime.now()).execute();
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(DmlUtilsTestFixtures.ADMIN);
        cfg.setPassword(DmlUtilsTestFixtures.ADMIN_PASSWORD);
        cfg.setMaximumPoolSize(1);
        try (var admin = new HikariDataSource(cfg)) {
            SchemaMigrator.migrate(admin, new DmlUtilsInstaller(true));
        }
        Set<String> changesets = new TreeSet<>();
        int checked = 0;
        for (var r : TenantExport.RETIRED) {
            if (!r.changeset().startsWith(TenantExport.P41_TABLE_CHANGESET_PREFIX)) continue;
            changesets.add(r.changeset());
            if (!PgCatalogProbes.tableExists(ctx, "nexus", r.table())) continue;   // aspect_extraction_queue is absent on the fixture
            assertThat(PgCatalogProbes.columnExists(ctx, "nexus", r.table(), r.column())).as("step 4 dropped %s.%s", r.table(), r.column()).isFalse();
            checked++;
        }
        assertThat(checked).as("non-vacuity: the step-4 name columns of the tables the fixture has (13 of the retired list, less the absent queue's)").isEqualTo(12);
        var recorded = ctx.select(DSL.field(DSL.name("id"), String.class)).from(DSL.table(DSL.name("public", "databasechangelog")))
            .where(DSL.field(DSL.name("id"), String.class).in(changesets)).fetch(DSL.field(DSL.name("id"), String.class));
        assertThat(recorded).as("the eleven step-4 changesets are recorded in databasechangelog").containsExactlyInAnyOrderElementsOf(changesets).hasSize(11);
    }
}
