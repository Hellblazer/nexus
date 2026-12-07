// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.DmlUtilsTestFixtures;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import dev.nexus.service.db.DmlUtilsInstaller;
import dev.nexus.service.db.SchemaMigrator;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;

import java.sql.Connection;
import java.time.OffsetDateTime;

/**
 * RDR-229 P4.1 step 4, Phase E (nexus-p2m1x.35): what the step-4 tests share, in the shape of Phase F's {@code P41Step5Support} (the same method names, so the two fold into one
 * fixture when they meet): the store the real path leaves at POST2, with the drop move planted complete, then {@link #migrate} walks the real Liquibase tree, so the eleven step-4
 * changesets apply at that one boot. {@link Rdr229RealStep4Store}'s shape is {@link #bootRealPost2} then {@link #migrate}.
 */
public final class P41Step4Support {

    static final String DROP = "rdr229-p41-drop";

    private P41Step4Support() { }

    /** The store the real drop leaves at POST2, the drop move planted complete, nothing migrated since: the drop move's real {@code on_complete} (the functions become id-only) ran first. */
    public static void bootRealPost2(Connection su) throws Exception {
        Rdr229PostDropSchemaFixture.bootPreDropStore(su);
        P41RealDrop.apply(su);
        Rdr229PostDropSchemaFixture.applyShapeOnly(Shape.POST2, su);
        plantTheCompletedDropMove(DSL.using(su, SQLDialect.POSTGRES));
    }

    /**
     * {@link #bootRealPost2}'s store without the drop move's on_complete: the POST2 shape, the drop move planted complete, and every function body the changelog's last definer's. The store the
     * P3.5b reader census describes (its objects are the changelog's last definers); after {@link #migrate} it is the store step 4 leaves, with the eleven {@code <table>_name_from_id} functions dropped.
     */
    public static void bootPost2WithTheChangelogBodies(Connection su) throws Exception {
        Rdr229PostDropSchemaFixture.bootPreDropStore(su);
        Rdr229PostDropSchemaFixture.applyShapeOnly(Shape.POST2, su);
        plantTheCompletedDropMove(DSL.using(su, SQLDialect.POSTGRES));
    }

    /** The drop move, complete: step 4's precondition needs it. */
    public static void plantTheCompletedDropMove(DSLContext ctx) {
        ctx.insertInto(DATA_MOVES).set(DATA_MOVES.LABEL, DROP).set(DATA_MOVES.TEMPLATE, "the template text of a move")
            .set(DATA_MOVES.DRIVING_SCHEMA, "nexus").set(DATA_MOVES.DRIVING_TABLE, "chunks").set(DATA_MOVES.CHUNK_SIZE, 1000)
            .set(DATA_MOVES.SLEEP_MS, 50).set(DATA_MOVES.STATEMENT_TIMEOUT_MS, 1400)
            .set(DATA_MOVES.VERIFICATION, "the verification query of a move").set(DATA_MOVES.CHANGESET_ID, "engine:" + DROP + ":test")
            .set(DATA_MOVES.COMPLETED_AT, OffsetDateTime.now()).execute();
    }

    /** The engine's next boot over the real changelog tree. */
    public static void migrate(Connection su) throws Exception {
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
