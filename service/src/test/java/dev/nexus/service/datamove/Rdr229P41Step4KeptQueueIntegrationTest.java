// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;
import static org.assertj.core.api.Assertions.assertThat;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.db.SchemaMigrator;
import liquibase.Contexts;
import liquibase.LabelExpression;
import liquibase.Liquibase;
import liquibase.database.Database;
import liquibase.database.DatabaseFactory;
import liquibase.database.jvm.JdbcConnection;
import liquibase.resource.ClassLoaderResourceAccessor;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.Test;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.time.OffsetDateTime;
import java.util.List;

/**
 * RDR-229 P4.1 step 4, Phase E (nexus-p2m1x.35): the retired aspect queue where an install KEPT the table (the migrating role owns it, as
 * production's does). Its changeset {@code rdr229-p41-step4-aspect_extraction_queue} waits like the other ten (its stamp label, the drop move,
 * the replacement index, the validated id CHECK), one condition at a time, and then drops its name column, W-B trigger and function. Where the table
 * is absent it is recorded at once ({@code Rdr229P41Step4ChangesetsIntegrationTest}).
 */
class Rdr229P41Step4KeptQueueIntegrationTest {

    private static final String ADMIN_ROLE = "nexus_admin_p41e_queue";
    private static final String ADMIN_PASS = "nexus_admin_p41e_queue_pass";
    private static final String ID = "rdr229-p41-step4-aspect_extraction_queue";
    private static final String STAMP = "rdr229-stamp-aspect_extraction_queue";
    private static final String DROP = "rdr229-p41-drop";
    private static final String CHECK = "aspect_extraction_queue_collection_id_not_null";
    private static final String INDEX = "idx_aspect_queue_collection_id";
    private static final String TRIGGER = "trg_aspect_extraction_queue_name_from_id";
    private static final org.jooq.Table<?> QUEUE = DSL.table(DSL.name("nexus", "aspect_extraction_queue"));

    @Test
    void aKeptQueueWaitsOnEachConditionInTurnThenDropsItsColumnTriggerAndFunction() throws Exception {
        PostgreSQLContainer<?> pg = PgContainerHelper.startEmptyDatabase();
        try {
            try (Connection su = pg.createConnection("")) {
                PgContainerHelper.bootstrapNonSuperuserOwner(su, ADMIN_ROLE, ADMIN_PASS);
            }
            try (HikariDataSource ds = adminPool(pg)) {
                migrateUpTo(ds, "vectors-088-1");
                try (Connection owner = ds.getConnection()) {
                    owner.setAutoCommit(true);
                    DSLContext o = DSL.using(owner, SQLDialect.POSTGRES);
                    o.createTable(QUEUE).column("tenant_id", SQLDataType.CLOB.nullable(false)).column("collection", SQLDataType.CLOB.nullable(false))
                        .column("collection_id", SQLDataType.BIGINT).execute();
                }
                SchemaMigrator.migrate(ds);   // the P3.1 expand and the W-B trigger reach the kept table (vectors-088-10, vectors-090-15)
                try (Connection su = pg.createConnection("")) {
                    su.setAutoCommit(true);
                    DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
                    assertThat(triggerExists(ctx)).as("premise: the kept queue carries its W-B trigger").isTrue();
                    assertThat(PgCatalogProbes.constraintCount(ctx, CHECK)).as("premise: and its id CHECK").isEqualTo(1);

                    // 1. nothing is ready: the stamp label was never registered (the table was absent when the moves were)
                    SchemaMigrator.migrate(ds);
                    assertSkipped(ctx, "no stamp label");

                    // 2. the stamp label is complete, the drop move is registered and open
                    var copy = ctx.selectFrom(DATA_MOVES).where(DATA_MOVES.LABEL.eq("rdr229-stamp-document_aspects")).fetchOne().copy();
                    copy.setLabel(STAMP);
                    copy.setDrivingTable("aspect_extraction_queue");
                    copy.setCompletedAt(OffsetDateTime.now());
                    ctx.insertInto(DATA_MOVES).set(copy).execute();
                    var drop = ctx.selectFrom(DATA_MOVES).where(DATA_MOVES.LABEL.eq("rdr229-stamp-document_aspects")).fetchOne().copy();
                    drop.setLabel(DROP);
                    drop.setDrivingTable("chunks");
                    drop.setChangesetId("engine:" + DROP + ":test");
                    drop.setCompletedAt(null);
                    ctx.insertInto(DATA_MOVES).set(drop).execute();
                    SchemaMigrator.migrate(ds);
                    assertSkipped(ctx, "drop move open");
                    assertThat(PgCatalogProbes.constraintValidated(ctx, CHECK)).as("vectors-088-20 validated the id CHECK once the stamp completed").isTrue();

                    // 3. the drop move is complete; the replacement index is not built
                    ctx.update(DATA_MOVES).set(DATA_MOVES.COMPLETED_AT, OffsetDateTime.now()).where(DATA_MOVES.LABEL.eq(DROP)).execute();
                    SchemaMigrator.migrate(ds);
                    assertSkipped(ctx, "no replacement index");

                    // 4. the index is built and valid; the id CHECK is put back to not validated (vectors-088-20 is recorded and does not run again)
                    try (Connection owner = ds.getConnection()) {
                        owner.setAutoCommit(true);
                        DSL.using(owner, SQLDialect.POSTGRES).createIndex(DSL.name(INDEX)).on(QUEUE, DSL.field(DSL.name("tenant_id")),
                            DSL.field(DSL.name("collection_id"))).execute();
                    }
                    setCheckValidated(ctx, false);
                    SchemaMigrator.migrate(ds);
                    assertSkipped(ctx, "id CHECK not validated");
                    setCheckValidated(ctx, true);
                    SchemaMigrator.migrate(ds);

                    // 5. everything holds
                    assertThat(recorded(ctx)).as("applied once every condition holds").isTrue();
                    assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "aspect_extraction_queue", "collection")).as("the name column is gone").isFalse();
                    assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "aspect_extraction_queue", "collection_id")).isTrue();
                    assertThat(triggerExists(ctx)).as("the W-B trigger is gone").isFalse();
                    assertThat(PgCatalogProbes.routineExists(ctx, "nexus", "aspect_extraction_queue_name_from_id")).as("and its function").isFalse();
                    ctx.insertInto(QUEUE).columns(DSL.field(DSL.name("tenant_id"), String.class), DSL.field(DSL.name("collection_id"), Long.class))
                        .values("p41q", 1L).execute();
                }
            }
        } finally {
            pg.stop();
        }
    }

    private static void assertSkipped(DSLContext ctx, String why) {
        assertThat(recorded(ctx)).as("%s: skipped and unrecorded", why).isFalse();
        assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "aspect_extraction_queue", "collection")).as("%s: the name column stays", why).isTrue();
        assertThat(triggerExists(ctx)).as("%s: the W-B trigger stays", why).isTrue();
    }

    private static boolean recorded(DSLContext ctx) {
        return ctx.fetchExists(DSL.selectOne().from(DSL.table(DSL.name("public", "databasechangelog"))).where(DSL.field(DSL.name("id"), String.class).eq(ID)));
    }

    private static boolean triggerExists(DSLContext ctx) {
        return ctx.fetchExists(DSL.table(DSL.name("pg_catalog", "pg_trigger")), DSL.field(DSL.name("tgname"), String.class).eq(TRIGGER));
    }

    private static void setCheckValidated(DSLContext ctx, boolean validated) {
        int n = ctx.update(DSL.table(DSL.name("pg_catalog", "pg_constraint"))).set(DSL.field(DSL.name("convalidated"), Boolean.class), validated)
            .where(DSL.field(DSL.name("conname"), String.class).eq(CHECK)).execute();
        assertThat(n).isEqualTo(1);
    }

    private static HikariDataSource adminPool(PostgreSQLContainer<?> pg) {
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(ADMIN_ROLE);
        cfg.setPassword(ADMIN_PASS);
        cfg.setMaximumPoolSize(2);
        cfg.setPoolName("nexus-admin-p41e-queue");
        return new HikariDataSource(cfg);
    }

    private static void migrateUpTo(HikariDataSource ds, String changesetId) throws Exception {
        try (Connection conn = ds.getConnection()) {
            Database database = DatabaseFactory.getInstance().findCorrectDatabaseImplementation(new JdbcConnection(conn));
            try (Liquibase liquibase = new Liquibase("db/changelog/db.changelog-master.xml", new ClassLoaderResourceAccessor(), database)) {
                List<liquibase.changelog.ChangeSet> unrun = liquibase.listUnrunChangeSets(new Contexts(), new LabelExpression());
                int idx = -1;
                for (int i = 0; i < unrun.size(); i++) {
                    if (changesetId.equals(unrun.get(i).getId())) {
                        idx = i;
                        break;
                    }
                }
                assertThat(idx).as("%s must be pending in the HEAD changelog", changesetId).isGreaterThanOrEqualTo(0);
                liquibase.update(idx, new Contexts(), new LabelExpression());
            }
        }
    }
}
