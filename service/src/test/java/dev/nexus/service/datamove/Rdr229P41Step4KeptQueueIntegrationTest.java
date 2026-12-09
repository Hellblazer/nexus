// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;
import static org.assertj.core.api.Assertions.assertThat;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.db.Rdr229P41Step4ChangelogPinsTest;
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
    private static final String OTHER_OWNER = "p41e_queue_other_owner";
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

                    // Every condition but one holds in each round (the others are set first), so deleting a clause of the precondition turns its round red.
                    // Ready: the replacement index built, the id CHECK validated (the catalog row, as the P3.1 down-step leaves it), the drop move complete.
                    try (Connection owner = ds.getConnection()) {
                        owner.setAutoCommit(true);
                        createIndex(owner);
                    }
                    setCheckValidated(ctx, true);
                    var drop = ctx.selectFrom(DATA_MOVES).where(DATA_MOVES.LABEL.eq("rdr229-stamp-document_aspects")).fetchOne().copy();
                    drop.setLabel(DROP);
                    drop.setDrivingTable("chunks");
                    drop.setChangesetId("engine:" + DROP + ":test");
                    drop.setCompletedAt(OffsetDateTime.now());
                    ctx.insertInto(DATA_MOVES).set(drop).execute();

                    // 1. only the stamp label is missing (the table was absent when the moves were registered)
                    SchemaMigrator.migrate(ds);
                    assertSkipped(ctx, "no stamp label");

                    // 2. the stamp label is complete, the drop move is registered and open: only the drop move fails
                    var copy = ctx.selectFrom(DATA_MOVES).where(DATA_MOVES.LABEL.eq("rdr229-stamp-document_aspects")).fetchOne().copy();
                    copy.setLabel(STAMP);
                    copy.setDrivingTable("aspect_extraction_queue");
                    copy.setCompletedAt(OffsetDateTime.now());
                    ctx.insertInto(DATA_MOVES).set(copy).execute();
                    ctx.update(DATA_MOVES).setNull(DATA_MOVES.COMPLETED_AT).where(DATA_MOVES.LABEL.eq(DROP)).execute();
                    SchemaMigrator.migrate(ds);
                    assertSkipped(ctx, "drop move open");
                    ctx.update(DATA_MOVES).set(DATA_MOVES.COMPLETED_AT, OffsetDateTime.now()).where(DATA_MOVES.LABEL.eq(DROP)).execute();

                    // 3. the table is owned by a role the migrating role is not a member of (production's owner arm): only the owner fails
                    PgContainerHelper.createNologinRole(su, OTHER_OWNER);
                    PgContainerHelper.alterTableOwner(su, QUEUE, OTHER_OWNER);
                    SchemaMigrator.migrate(ds);
                    assertSkipped(ctx, "owned by a role the migrating role does not hold");
                    assertThat(preconditionValue(ds)).as("the precondition itself, run as the migrating role, answers 0: only the owner arm fails (not a body failure after it passed)")
                        .isEqualTo(0);
                    PgContainerHelper.alterTableOwner(su, QUEUE, ADMIN_ROLE);

                    // 4. the replacement index is gone: only the index fails
                    PgContainerHelper.dropIndex(su, "nexus", INDEX);   // jOOQ's dropIndex renders the name unqualified on POSTGRES
                    SchemaMigrator.migrate(ds);
                    assertSkipped(ctx, "no replacement index");
                    try (Connection owner = ds.getConnection()) {
                        owner.setAutoCommit(true);
                        createIndex(owner);
                    }

                    // 5. the id CHECK is not validated: only the CHECK fails
                    setCheckValidated(ctx, false);
                    SchemaMigrator.migrate(ds);
                    assertSkipped(ctx, "id CHECK not validated");
                    setCheckValidated(ctx, true);
                    assertThat(preconditionValue(ds)).as("with every condition holding the precondition answers 1: round 3's 0 was the owner arm alone").isEqualTo(1);
                    SchemaMigrator.migrate(ds);

                    // 6. everything holds
                    assertThat(recorded(ctx)).as("applied once every condition holds").isTrue();
                    assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "aspect_extraction_queue", "collection")).as("the name column is gone").isFalse();
                    assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "aspect_extraction_queue", "collection_id")).isTrue();
                    assertThat(triggerExists(ctx)).as("the W-B trigger is gone").isFalse();
                    assertThat(PgCatalogProbes.routineExists(ctx, "nexus", "aspect_extraction_queue_name_from_id")).as("and its function").isFalse();
                    ctx.insertInto(QUEUE).columns(DSL.field(DSL.name("tenant_id"), String.class), DSL.field(DSL.name("collection_id"), Long.class))
                        .values("p41q", 1L).execute();

                    // 7. the arm for a table whose name column is already gone: with the stamp label and the drop move both open again, the precondition
                    // still passes (nothing is left to drop), so the changeset is recorded at once and never waits for a restart for ever
                    ctx.deleteFrom(DSL.table(DSL.name("public", "databasechangelog"))).where(DSL.field(DSL.name("id"), String.class).eq(ID)).execute();
                    ctx.update(DATA_MOVES).setNull(DATA_MOVES.COMPLETED_AT).where(DATA_MOVES.LABEL.in(STAMP, DROP)).execute();
                    assertThat(recorded(ctx)).as("premise: the row is gone").isFalse();
                    SchemaMigrator.migrate(ds);
                    assertThat(recorded(ctx)).as("no name column: recorded whatever else is open").isTrue();
                }
            }
        } finally {
            pg.stop();
        }
    }

    /** The changeset's own {@code <sqlCheck>} text (read as the Pins test reads it), run on a connection of the migrating role. */
    private static int preconditionValue(HikariDataSource ds) throws Exception {
        String check = Rdr229P41Step4ChangelogPinsTest.read().get(ID).checkText();
        try (Connection admin = ds.getConnection()) {
            return ((Number) DSL.using(admin, SQLDialect.POSTGRES).fetchValue(check)).intValue();
        }
    }

    private static void createIndex(Connection owner) {
        DSL.using(owner, SQLDialect.POSTGRES).createIndex(DSL.name(INDEX)).on(QUEUE, DSL.field(DSL.name("tenant_id")), DSL.field(DSL.name("collection_id"))).execute();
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
