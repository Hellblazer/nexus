// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import ch.qos.logback.classic.Level;
import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.db.AspectDocIdIndexCheck;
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
import org.jooq.exception.DataAccessException;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;
import org.slf4j.LoggerFactory;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.sql.SQLException;
import java.time.OffsetDateTime;
import java.util.List;

import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;
import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_ASPECTS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatCode;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * nexus-8ps97: {@code aspects-006-1} / {@code aspects-006-2} give {@code nexus.document_aspects} a UNIQUE index on
 * {@code (tenant_id, collection_id, doc_id)}, and the changeset that builds it WAITS: a preCondition with
 * {@code onFail="CONTINUE" onError="CONTINUE"} that {@code nexus.document_aspects_doc_id_duplicates_unscoped()} is 0, a body
 * with {@code failOnError="false"}. A local install may still hold duplicates from before engine-service-v0.1.205, so the
 * changeset never deletes a row and never fails a boot (Sam 2026-11-10: no boot-time data migration): with duplicates it is
 * skipped UNRECORDED, re-evaluated at every boot, and {@code SchemaMigrator} logs one warning naming
 * {@code nx enrich aspects-duplicates --apply}; without them the index is built.
 *
 * <p>Every test runs as a NOBYPASSRLS, non-superuser owner (the production migration role's shape): the table is FORCE ROW
 * LEVEL SECURITY, the counter reads every tenant through {@code document_aspects_owner_read} (catalog-050-2). Rows are
 * seeded as superuser with foreign keys switched off, as a store that held rows before the foreign keys did.
 */
class AspectDocIdUniqueIndexLiquibaseTest {

    private static final String ADMIN_ROLE = "nexus_admin_aspdoc";
    private static final String ADMIN_PASS = "nexus_admin_aspdoc_pass";
    private static final String MASTER_CHANGELOG = "db/changelog/db.changelog-master.xml";

    private static final String HELPER_CHANGESET = "aspects-006-1";
    private static final String INDEX_CHANGESET = "aspects-006-2";
    /** A changeset after aspects-006 in the master changelog: the walk went past the skip. */
    private static final String LATER_CHANGESET = "grants-nexus-svc-1";
    private static final String INDEX = "idx_doc_aspects_id_doc_id_uq";
    private static final String HELPER = "document_aspects_doc_id_duplicates_unscoped";

    // ── the index is built when there is no duplicate ──────────────────────────

    @Test
    void aFreshWalkWaitsForTheStampMove_thenBuildsTheIndex_andTheDatabaseRefusesASecondRowForADocument() throws Exception {
        PostgreSQLContainer<?> pg = PgContainerHelper.startEmptyDatabase();
        try {
            try (Connection su = pg.createConnection("")) {
                PgContainerHelper.bootstrapNonSuperuserOwner(su, ADMIN_ROLE, ADMIN_PASS);
            }
            try (HikariDataSource adminDs = adminPool(pg)) {
                // Boot 1: the stamp move rdr229-stamp-document_aspects is registered by this walk and runs after it, so the index waits
                // for it, with no duplicate anywhere (the same two-boot shape as collections-001-2).
                var logs = captureCheckLog();
                try {
                    assertThatCode(() -> SchemaMigrator.migrate(adminDs)).doesNotThrowAnyException();
                    assertWaiting(pg);
                    assertThat(logs.list.stream().filter(e -> e.getLevel().isGreaterOrEqual(Level.WARN)))
                        .as("a wait for the stamp move with no duplicate is not a warning: there is nothing for an operator to do").isEmpty();
                    assertThat(logs.list.stream().filter(e -> e.getLevel() == Level.INFO).map(ILoggingEvent::getFormattedMessage))
                        .singleElement().asString().contains("event=document_aspects_doc_id_index_absent")
                        .contains("rdr229-stamp-document_aspects");
                } finally {
                    releaseCheckLog(logs);
                }

                // The worker completes the move; boot 2 builds the index.
                try (Connection su = pg.createConnection("")) {
                    completeStampMove(su);
                }
                logs = captureCheckLog();
                try {
                    assertThatCode(() -> SchemaMigrator.migrate(adminDs)).doesNotThrowAnyException();
                    assertApplied(pg);
                    assertThat(logs.list.stream().filter(e -> e.getLevel().isGreaterOrEqual(Level.WARN)))
                        .as("a built index says nothing at WARN").isEmpty();
                    assertThat(logs.list.stream().map(ILoggingEvent::getFormattedMessage))
                        .anyMatch(m -> m.contains("event=document_aspects_doc_id_index_present"));
                } finally {
                    releaseCheckLog(logs);
                }
                try (Connection su = pg.createConnection("")) {
                    seed(su, "t1", "docs__a", 7L, "1.1.1", "path-a");
                    assertThatThrownBy(() -> seed(su, "t1", "docs__a", 7L, "1.1.1", "path-b"))
                        .as("a second row for the document, under another path")
                        .isInstanceOf(DataAccessException.class)
                        .hasMessageContaining(INDEX);
                    seed(su, "t1", "docs__a", 7L, "1.1.2", "path-b");          // another document, same collection
                    seed(su, "t1", "docs__b", 8L, "1.1.1", "path-a");          // the same document id, another collection
                    seed(su, "t2", "docs__a", 7L, "1.1.1", "path-a");          // another tenant
                    assertThat(rows(su)).isEqualTo(4L);
                }
            }
        } finally {
            pg.stop();
        }
    }

    // ── the index waits while a document holds two rows ────────────────────────

    @Test
    void duplicatesPresent_theIndexIsSkippedUnrecorded_noRowIsTouched_oneWarningNamesTheRemedy_andTheNextBootBuildsItOnceCleaned()
            throws Exception {
        PostgreSQLContainer<?> pg = PgContainerHelper.startEmptyDatabase();
        try {
            try (Connection su = pg.createConnection("")) {
                PgContainerHelper.bootstrapNonSuperuserOwner(su, ADMIN_ROLE, ADMIN_PASS);
            }
            try (HikariDataSource adminDs = adminPool(pg)) {
                migrateUpTo(adminDs, INDEX_CHANGESET);
                try (Connection su = pg.createConnection("")) {
                    seed(su, "t1", "docs__a", 7L, "1.1.1", "path-a");
                    seed(su, "t1", "docs__a", 7L, "1.1.1", "path-b");     // the duplicate
                    seed(su, "t1", "docs__a", 7L, "1.1.2", "path-c");     // not a duplicate
                    seed(su, "t2", "docs__a", 7L, "1.1.1", "path-a");     // another tenant's document, same id: not a duplicate
                    completeStampMove(su);
                    assertThat(duplicates(su)).as("premise: one duplicated document").isEqualTo(1L);
                }

                var logs = captureCheckLog();
                try {
                    assertThatCode(() -> SchemaMigrator.migrate(adminDs))
                        .as("a duplicate must never halt the boot").doesNotThrowAnyException();
                    assertWaiting(pg);
                    try (Connection su = pg.createConnection("")) {
                        assertThat(rows(su)).as("the changeset deleted nothing and rewrote nothing").isEqualTo(4L);
                        assertThat(duplicates(su)).isEqualTo(1L);
                    }
                    var warnings = logs.list.stream().filter(e -> e.getLevel().isGreaterOrEqual(Level.WARN)).toList();
                    assertThat(warnings).as("exactly one warning for the walk").hasSize(1);
                    assertThat(warnings.get(0).getFormattedMessage())
                        .contains("event=document_aspects_doc_id_index_waiting")
                        .contains("duplicate_groups=1")
                        .contains("first_groups=[tenant=t1 collection_id=7 doc_id=1.1.1]")
                        .contains("nx enrich aspects-duplicates --apply")
                        .contains("next engine start");

                    // A second boot is the same: still skipped, still unrecorded (CONTINUE, never MARK_RAN), one warning again.
                    logs.list.clear();
                    assertThatCode(() -> SchemaMigrator.migrate(adminDs)).doesNotThrowAnyException();
                    assertWaiting(pg);
                    assertThat(logs.list.stream().filter(e -> e.getLevel().isGreaterOrEqual(Level.WARN))).hasSize(1);
                } finally {
                    releaseCheckLog(logs);
                }

                // The operator runs aspects-duplicates --apply (a delete of the older row); the next boot builds the index.
                try (Connection su = pg.createConnection("")) {
                    DSL.using(su, SQLDialect.POSTGRES).deleteFrom(DOCUMENT_ASPECTS)
                        .where(DOCUMENT_ASPECTS.SOURCE_PATH.eq("path-b")).execute();
                }
                assertThatCode(() -> SchemaMigrator.migrate(adminDs)).doesNotThrowAnyException();
                assertApplied(pg);
            }
        } finally {
            pg.stop();
        }
    }

    /**
     * The counter lifts nothing: it reads whatever the migration role may read. With no owner-read policy that is no row (a
     * NOBYPASSRLS owner under FORCE sees nothing, so the counter answers 0), and the build, which reads the heap, is what
     * refuses a real duplicate: it fails under failOnError="false", the walk goes on and nothing is recorded.
     */
    @Test
    void aDuplicateTheCounterCannotSee_isRefusedByTheBuildItself_withoutHaltingTheBoot() throws Exception {
        PostgreSQLContainer<?> pg = PgContainerHelper.startEmptyDatabase();
        try {
            try (Connection su = pg.createConnection("")) {
                PgContainerHelper.bootstrapNonSuperuserOwner(su, ADMIN_ROLE, ADMIN_PASS);
            }
            try (HikariDataSource adminDs = adminPool(pg)) {
                migrateUpTo(adminDs, INDEX_CHANGESET);
                try (Connection su = pg.createConnection("")) {
                    PgContainerHelper.dropPolicyIfExists(su, DOCUMENT_ASPECTS, "document_aspects_owner_read");
                    seed(su, "t1", "docs__a", 7L, "1.1.1", "path-a");
                    seed(su, "t1", "docs__a", 7L, "1.1.1", "path-b");
                    completeStampMove(su);
                }
                try (Connection admin = adminDs.getConnection()) {
                    assertThat(duplicates(admin)).as("no policy, no rows, no duplicate seen").isEqualTo(0L);
                }

                var logs = captureCheckLog();
                try {
                    assertThatCode(() -> SchemaMigrator.migrate(adminDs))
                        .as("a refused build is logged and the walk goes on").doesNotThrowAnyException();
                    assertWaiting(pg);
                    assertThat(logs.list.stream().filter(e -> e.getLevel().isGreaterOrEqual(Level.WARN)))
                        .as("a duplicate the migration role cannot see is not a duplicate it can name: INFO, not a warning").isEmpty();
                    assertThat(logs.list.stream().map(ILoggingEvent::getFormattedMessage))
                        .anyMatch(m -> m.contains("event=document_aspects_doc_id_index_absent") && m.contains("duplicate_groups=0"));
                } finally {
                    releaseCheckLog(logs);
                }
                try (Connection su = pg.createConnection("")) {
                    assertThat(rows(su)).isEqualTo(2L);
                }
            }
        } finally {
            pg.stop();
        }
    }

    /**
     * Liquibase never runs a recorded changeset again, so an index dropped by hand (the downgrade step) is not rebuilt by a boot. The
     * boot says so, once, as a warning that gives the rebuild step; and the step works.
     */
    @Test
    void anIndexDroppedAfterTheChangesetWasRecorded_isReportedWithTheRebuildStep_andTheStepRebuildsIt() throws Exception {
        PostgreSQLContainer<?> pg = PgContainerHelper.startEmptyDatabase();
        try {
            try (Connection su = pg.createConnection("")) {
                PgContainerHelper.bootstrapNonSuperuserOwner(su, ADMIN_ROLE, ADMIN_PASS);
            }
            try (HikariDataSource adminDs = adminPool(pg)) {
                assertThatCode(() -> SchemaMigrator.migrate(adminDs)).doesNotThrowAnyException();
                try (Connection su = pg.createConnection("")) {
                    completeStampMove(su);
                }
                assertThatCode(() -> SchemaMigrator.migrate(adminDs)).doesNotThrowAnyException();
                assertApplied(pg);
                try (Connection su = pg.createConnection("")) {
                    PgContainerHelper.allowLegacyDuplicateAspects(DSL.using(su, SQLDialect.POSTGRES));   // the downgrade step
                    assertThat(PgCatalogProbes.indexExists(DSL.using(su, SQLDialect.POSTGRES), "nexus", INDEX)).isFalse();
                }

                var logs = captureCheckLog();
                try {
                    assertThatCode(() -> SchemaMigrator.migrate(adminDs)).doesNotThrowAnyException();
                    try (Connection su = pg.createConnection("")) {
                        assertThat(PgCatalogProbes.indexExists(DSL.using(su, SQLDialect.POSTGRES), "nexus", INDEX))
                            .as("a recorded changeset is not run again").isFalse();
                    }
                    var warnings = logs.list.stream().filter(e -> e.getLevel().isGreaterOrEqual(Level.WARN)).toList();
                    assertThat(warnings).as("one warning").hasSize(1);
                    assertThat(warnings.get(0).getFormattedMessage())
                        .contains("event=document_aspects_doc_id_index_missing_after_build")
                        .contains("public.databasechangelog").contains("id = 'aspects-006-2'")
                        .contains("restart");
                } finally {
                    releaseCheckLog(logs);
                }

                // the step the warning gives
                try (Connection su = pg.createConnection("")) {
                    assertThat(DSL.using(su, SQLDialect.POSTGRES).deleteFrom(DSL.table(DSL.name("public", "databasechangelog")))
                        .where(DSL.field(DSL.name("id"), String.class).eq(INDEX_CHANGESET)).execute()).isEqualTo(1);
                }
                assertThatCode(() -> SchemaMigrator.migrate(adminDs)).doesNotThrowAnyException();
                assertApplied(pg);
            }
        } finally {
            pg.stop();
        }
    }

    /** The counter reads every tenant through the owner-read policy and lifts FORCE ROW LEVEL SECURITY for none. */
    @Test
    void theCounterReadsEveryTenantThroughTheOwnerReadPolicy() throws Exception {
        PostgreSQLContainer<?> pg = PgContainerHelper.startEmptyDatabase();
        try {
            try (Connection su = pg.createConnection("")) {
                PgContainerHelper.bootstrapNonSuperuserOwner(su, ADMIN_ROLE, ADMIN_PASS);
            }
            try (HikariDataSource adminDs = adminPool(pg)) {
                migrateUpTo(adminDs, INDEX_CHANGESET);
                try (Connection su = pg.createConnection("")) {
                    // two tenants, each with one duplicated document, and a third document that is not duplicated
                    seed(su, "t1", "docs__a", 7L, "1.1.1", "path-a");
                    seed(su, "t1", "docs__a", 7L, "1.1.1", "path-b");
                    seed(su, "t2", "docs__c", 9L, "1.1.5", "path-a");
                    seed(su, "t2", "docs__c", 9L, "1.1.5", "path-b");
                    seed(su, "t3", "docs__e", 11L, "1.1.9", "path-a");
                }
                try (Connection admin = adminDs.getConnection()) {
                    DSLContext ctx = DSL.using(admin, SQLDialect.POSTGRES);
                    assertThat(ctx.fetchCount(DOCUMENT_ASPECTS)).as("the owner-read policy lets the migration role read every tenant")
                        .isEqualTo(5);
                    assertThat(duplicates(admin)).as("t1 and t2 each hold one duplicated document, t3 none").isEqualTo(2L);
                    assertThat(PgCatalogProbes.rowSecurity(ctx, "nexus", "document_aspects").forced())
                        .as("FORCE ROW LEVEL SECURITY was never lifted").isTrue();
                }
            }
        } finally {
            pg.stop();
        }
    }

    /**
     * A row no stamp has reached carries no collection_id, and NULLs are distinct in a unique index: such rows are outside the index and
     * outside the counter (the index waits for the stamp move for that reason, so what is left NULL after it is a row of no registered
     * collection). The index builds over them.
     */
    @Test
    void rowsWithNoCollectionId_areOutsideTheCounterAndTheIndex() throws Exception {
        PostgreSQLContainer<?> pg = PgContainerHelper.startEmptyDatabase();
        try {
            try (Connection su = pg.createConnection("")) {
                PgContainerHelper.bootstrapNonSuperuserOwner(su, ADMIN_ROLE, ADMIN_PASS);
            }
            try (HikariDataSource adminDs = adminPool(pg)) {
                migrateUpTo(adminDs, INDEX_CHANGESET);
                try (Connection su = pg.createConnection("")) {
                    DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
                    ctx.alterTable(DOCUMENT_ASPECTS).dropConstraintIfExists(DSL.name("document_aspects_collection_id_check")).execute();
                    seed(su, "t1", "docs__x", null, "1.1.2", "path-a");
                    seed(su, "t1", "docs__x", null, "1.1.2", "path-b");
                    completeStampMove(su);
                    assertThat(duplicates(su)).as("two rows with no collection_id are not a duplicate group").isEqualTo(0L);
                }
                assertThatCode(() -> SchemaMigrator.migrate(adminDs)).doesNotThrowAnyException();
                assertApplied(pg);
                try (Connection su = pg.createConnection("")) {
                    assertThat(rows(su)).as("nothing deleted").isEqualTo(2L);
                }
            }
        } finally {
            pg.stop();
        }
    }

    // ── assertions ──────────────────────────────────────────────────────────────

    /** The helper ran, the index changeset was skipped without a record, the index is absent, the walk went on. */
    private static void assertWaiting(PostgreSQLContainer<?> pg) throws Exception {
        try (Connection su = pg.createConnection("")) {
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            assertThat(changesetRecorded(su, HELPER_CHANGESET)).as("the helper changeset is recorded").isTrue();
            assertThat(PgCatalogProbes.routineExists(ctx, "nexus", HELPER)).isTrue();
            assertThat(PgCatalogProbes.indexExists(ctx, "nexus", INDEX)).as("the index is absent").isFalse();
            assertThat(changesetRecorded(su, INDEX_CHANGESET))
                .as("CONTINUE skips the changeset WITHOUT recording it (MARK_RAN would stop the retry)").isFalse();
            assertThat(changesetRecorded(su, LATER_CHANGESET)).as("the walk went past the skip").isTrue();
            assertThat(PgCatalogProbes.rowSecurity(ctx, "nexus", "document_aspects").forced())
                .as("the guard left FORCE ROW LEVEL SECURITY on").isTrue();
        }
    }

    private static void assertApplied(PostgreSQLContainer<?> pg) throws Exception {
        try (Connection su = pg.createConnection("")) {
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            assertThat(PgCatalogProbes.indexExists(ctx, "nexus", INDEX)).as("the index exists").isTrue();
            assertThat(changesetRecorded(su, INDEX_CHANGESET)).isTrue();
            String def = PgCatalogProbes.indexDef(ctx, "nexus", INDEX);
            assertThat(def).contains("UNIQUE").contains("(tenant_id, collection_id, doc_id)");
            assertThat(def).as("no predicate: doc_id is NOT NULL and NULL collection ids are distinct").doesNotContain("WHERE");
            assertThat(PgCatalogProbes.rowSecurity(ctx, "nexus", "document_aspects").forced())
                .as("FORCE ROW LEVEL SECURITY stays on").isTrue();
        }
    }

    // ── fixtures ────────────────────────────────────────────────────────────────

    private static void seed(Connection su, String tenant, String collection, Long collectionId, String docId, String sourcePath)
            throws SQLException {
        DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
        ctx.set(DSL.name("session_replication_role"), DSL.inline("replica")).execute();   // the foreign keys to the registry and the catalog
        ctx.insertInto(DOCUMENT_ASPECTS, DOCUMENT_ASPECTS.TENANT_ID, DOCUMENT_ASPECTS.COLLECTION, DOCUMENT_ASPECTS.COLLECTION_ID,
                DOCUMENT_ASPECTS.SOURCE_PATH, DOCUMENT_ASPECTS.EXTRACTED_AT, DOCUMENT_ASPECTS.MODEL_VERSION,
                DOCUMENT_ASPECTS.EXTRACTOR_NAME, DOCUMENT_ASPECTS.SOURCE_URI, DOCUMENT_ASPECTS.DOC_ID)
            .values(tenant, collection, collectionId, sourcePath, OffsetDateTime.now(), "v1", "test", "file:///" + sourcePath, docId)
            .execute();
    }

    /** The worker's part: rdr229-stamp-document_aspects (registered by vectors-070) completes. */
    private static void completeStampMove(Connection su) {
        assertThat(DSL.using(su, SQLDialect.POSTGRES).update(DATA_MOVES).set(DATA_MOVES.COMPLETED_AT, java.time.OffsetDateTime.now())
            .where(DATA_MOVES.LABEL.eq("rdr229-stamp-document_aspects")).execute())
            .as("the stamp move is registered by the walk").isEqualTo(1);
    }

    private static long rows(Connection su) {
        return DSL.using(su, SQLDialect.POSTGRES).fetchCount(DOCUMENT_ASPECTS);
    }

    private static Long duplicates(Connection conn) {
        return DSL.using(conn, SQLDialect.POSTGRES).select(
            DSL.function(DSL.name("nexus", HELPER), Long.class)).fetchOne(0, Long.class);
    }

    private static ListAppender<ILoggingEvent> captureCheckLog() {
        var appender = new ListAppender<ILoggingEvent>();
        appender.start();
        Logger logger = (Logger) LoggerFactory.getLogger(AspectDocIdIndexCheck.class);
        logger.addAppender(appender);
        return appender;
    }

    private static void releaseCheckLog(ListAppender<ILoggingEvent> appender) {
        ((Logger) LoggerFactory.getLogger(AspectDocIdIndexCheck.class)).detachAppender(appender);
        appender.stop();
    }

    private static HikariDataSource adminPool(PostgreSQLContainer<?> pg) {
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(ADMIN_ROLE);
        cfg.setPassword(ADMIN_PASS);
        cfg.setMaximumPoolSize(2);
        cfg.setPoolName("nexus-admin-aspdoc");
        return new HikariDataSource(cfg);
    }

    private static void migrateUpTo(HikariDataSource ds, String changesetId) throws Exception {
        try (Connection conn = ds.getConnection()) {
            Database database = DatabaseFactory.getInstance()
                .findCorrectDatabaseImplementation(new JdbcConnection(conn));
            try (Liquibase liquibase = new Liquibase(MASTER_CHANGELOG, new ClassLoaderResourceAccessor(), database)) {
                List<liquibase.changelog.ChangeSet> unrun =
                    liquibase.listUnrunChangeSets(new Contexts(), new LabelExpression());
                int idx = -1;
                for (int i = 0; i < unrun.size(); i++) {
                    if (changesetId.equals(unrun.get(i).getId())) {
                        idx = i;
                        break;
                    }
                }
                assertThat(idx).as("%s must be pending in the HEAD changelog", changesetId)
                    .isGreaterThanOrEqualTo(0);
                liquibase.update(idx, new Contexts(), new LabelExpression());
            }
        }
    }

    private static boolean changesetRecorded(Connection conn, String changesetId) {
        return DSL.using(conn, SQLDialect.POSTGRES).fetchExists(
            DSL.selectOne().from(DSL.table(DSL.name("public", "databasechangelog")))
                .where(DSL.field(DSL.name("id"), String.class).eq(changesetId)));
    }
}
