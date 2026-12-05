// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;
import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_ASPECTS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatCode;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.datamove.IdNotNullSignal;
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
import org.junit.jupiter.api.Test;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.List;

/**
 * RDR-229 P4.1 step 0, A1 (nexus-p2m1x.35, P41-A1): on every table whose name column was NOT NULL, a {@code CHECK (<id> IS NOT NULL)} is
 * added NOT VALID in a plain changeset and validated once the table's stamp label has completed, so that after P4.1 drops the name key no
 * id twin can be escaped by a NULL id (design [53192] section 2, "NULL ids"). The CHECK is the guard; nothing runs SET NOT NULL.
 *
 * <p>Two shapes of validation. The seven tables outside the chunk family are validated by a CONTINUE changeset ({@code vectors-088-13} to
 * {@code -19}, the retired queue's {@code -20}) that waits for the stamp label and is skipped, unrecorded, while a row violates. The
 * chunk-family tables ({@code chunk_orphaned_at}, {@code catalog_document_chunks}, and from A1 round 2 {@code topic_assignments}) are validated by a registered data move's
 * {@code on_complete} ({@code Rdr229P41IdNotNullMovesIntegrationTest}), because the CONTINUE-chunks lint refuses a chunk-family name in a
 * CONTINUE changeset. The registry's {@code catalog_collections_superseded_by_id_check} is validated by a CONTINUE changeset
 * ({@code vectors-088-21}) that also waits for the stamp label.
 */
class Rdr229P41IdNotNullChecksTest {

    private static final String ADMIN_ROLE = "nexus_admin_p41idnn";
    private static final String ADMIN_PASS = "nexus_admin_p41idnn_pass";
    private static final String MASTER_CHANGELOG = "db/changelog/db.changelog-master.xml";
    static final String CHANGELOG = "db/changelog/vectors-088-rdr229-p41-id-not-null.xml";

    /** table, id column, constraint, adding changeset, validating changeset (null: a data move), stamp label. */
    record Check(String table, String idColumn, String constraint, String addId, String validateId, String stampLabel) {
        static Check of(String table, String idColumn, String addId, String validateId) {
            return new Check(table, idColumn, table + "_" + idColumn + "_not_null", addId, validateId, "rdr229-stamp-" + table);
        }
    }

    static final List<Check> CHUNK_FAMILY = List.of(
        Check.of("chunk_orphaned_at", "collection_id", "vectors-088-1", null),
        Check.of("catalog_document_chunks", "collection_id", "vectors-088-2", null),
        Check.of("topic_assignments", "source_collection_id", "vectors-088-22", null));

    static final List<Check> CONTINUE_VALIDATED = List.of(
        Check.of("document_aspects", "collection_id", "vectors-088-3", "vectors-088-13"),
        Check.of("topics", "collection_id", "vectors-088-4", "vectors-088-14"),
        Check.of("taxonomy_meta", "collection_id", "vectors-088-5", "vectors-088-15"),
        Check.of("canary_query_ring", "collection_id", "vectors-088-6", "vectors-088-16"),
        Check.of("chash_remap", "source_collection_id", "vectors-088-7", "vectors-088-17"),
        Check.of("pdf_pipeline", "collection_id", "vectors-088-8", "vectors-088-18"),
        Check.of("reembed_jobs", "source_collection_id", "vectors-088-9", "vectors-088-19"));

    static final String QUEUE_ADD = "vectors-088-10";
    static final String QUEUE_VALIDATE = "vectors-088-20";
    static final String QUEUE_CHECK = "aspect_extraction_queue_collection_id_not_null";
    static final String REGISTRY_VALIDATE = "vectors-088-21";
    static final String REGISTRY_CHECK = "catalog_collections_superseded_by_id_check";
    static final String REGISTRY_STAMP = "rdr229-stamp-catalog_collections";

    // ── the CHECKs exist, NOT VALID, on a fresh install ────────────────────────────────────────────────────────

    @Test
    void everyTableHasItsIdNotNullCheckNotValidOnAFreshInstall_andTheQueueIsAbsentWithoutError() throws Exception {
        try (Fixture f = Fixture.fresh()) {
            DSLContext ctx = f.superuser();
            var defs = PgCatalogProbes.constraintDefinitionsIn(ctx, List.of("nexus"));
            for (Check c : concat(CHUNK_FAMILY, CONTINUE_VALIDATED)) {
                assertThat(defs).as("%s carries %s", c.table(), c.constraint())
                    .anyMatch(d -> d.table().equals(c.table()) && d.conname().equals(c.constraint())
                        && d.definition().startsWith("CHECK ((" + c.idColumn() + " IS NOT NULL))"));
                assertThat(PgCatalogProbes.constraintValidated(ctx, c.constraint()))
                    .as("%s: NOT VALID until its stamp label has completed", c.constraint()).isFalse();
                assertThat(recorded(ctx, c.addId())).as("%s is a plain changeset, recorded", c.addId()).isTrue();
            }
            assertThat(PgCatalogProbes.tableExists(ctx, "nexus", "aspect_extraction_queue"))
                .as("premise: the retired queue is absent on a fresh install").isFalse();
            assertThat(recorded(ctx, QUEUE_ADD)).as("the guarded queue changeset still ran, as a no-op").isTrue();
            assertThat(recorded(ctx, QUEUE_VALIDATE)).as("the queue's validation (-20) passes its precondition on an absent table and is recorded as a no-op").isTrue();
            assertThat(PgCatalogProbes.constraintExists(ctx, QUEUE_CHECK)).isFalse();
        }
    }

    // ── CONTINUE validation: waits for the stamp label, skips while a row violates ──────────────────────────────

    @Test
    void validationWaitsForTheStampLabel_thenValidatesAndRecords_forEveryContinueValidatedTable() throws Exception {
        try (Fixture f = Fixture.fresh()) {
            DSLContext ctx = f.superuser();
            assertThatCode(() -> SchemaMigrator.migrate(f.adminDs)).doesNotThrowAnyException();   // a boot with every stamp label open
            for (Check c : CONTINUE_VALIDATED) {
                assertThat(PgCatalogProbes.constraintValidated(ctx, c.constraint())).as("%s: label open, still NOT VALID", c.table()).isFalse();
                assertThat(recorded(ctx, c.validateId())).as("%s: a CONTINUE skip records nothing", c.validateId()).isFalse();
                completeMove(ctx, c.stampLabel());
            }
            assertThatCode(() -> SchemaMigrator.migrate(f.adminDs)).doesNotThrowAnyException();
            for (Check c : CONTINUE_VALIDATED) {
                assertThat(PgCatalogProbes.constraintValidated(ctx, c.constraint())).as("%s: validated at the boot after the label", c.table()).isTrue();
                assertThat(recorded(ctx, c.validateId())).as("%s recorded", c.validateId()).isTrue();
            }
        }
    }

    @Test
    void aViolatingRowKeepsTheCheckNotValidAndTheChangesetUnrecorded_untilTheRowIsRepaired() throws Exception {
        try (Fixture f = Fixture.fresh()) {
            DSLContext ctx = f.superuser();
            Check c = CONTINUE_VALIDATED.get(0);   // document_aspects
            // a violator can only exist from before the CHECK: take it off, write a row with no id, put it back NOT VALID
            ctx.alterTable(DOCUMENT_ASPECTS).dropConstraint(c.constraint()).execute();
            ctx.alterTable(DOCUMENT_ASPECTS).dropConstraint("document_aspects_collection_id_check").execute();
            ctx.set(DSL.name("session_replication_role"), DSL.inline("replica")).execute();
            ctx.insertInto(DOCUMENT_ASPECTS)
                .set(DOCUMENT_ASPECTS.TENANT_ID, "p41idnn").set(DOCUMENT_ASPECTS.COLLECTION, "docs__orphan")
                .set(DOCUMENT_ASPECTS.SOURCE_PATH, "/a.md").set(DOCUMENT_ASPECTS.EXTRACTED_AT, OffsetDateTime.now())
                .set(DOCUMENT_ASPECTS.MODEL_VERSION, "v").set(DOCUMENT_ASPECTS.EXTRACTOR_NAME, "x").set(DOCUMENT_ASPECTS.DOC_ID, "doc1")
                .set(DOCUMENT_ASPECTS.SOURCE_URI, "chroma://docs__orphan/a.md")
                .execute();
            ctx.set(DSL.name("session_replication_role"), DSL.inline("origin")).execute();
            replay(f, c.addId());   // the CHECK again, NOT VALID: it scans nothing, so the violator stays
            completeMove(ctx, c.stampLabel());

            assertThatCode(() -> SchemaMigrator.migrate(f.adminDs)).doesNotThrowAnyException();
            assertThat(PgCatalogProbes.constraintValidated(ctx, c.constraint())).as("a row violates: not validated").isFalse();
            assertThat(recorded(ctx, c.validateId())).as("and the changeset is skipped, unrecorded, retried each boot").isFalse();

            ctx.deleteFrom(DOCUMENT_ASPECTS).where(DOCUMENT_ASPECTS.TENANT_ID.eq("p41idnn")).execute();
            assertThatCode(() -> SchemaMigrator.migrate(f.adminDs)).doesNotThrowAnyException();
            assertThat(PgCatalogProbes.constraintValidated(ctx, c.constraint())).as("repaired: the next boot validates").isTrue();
            assertThat(recorded(ctx, c.validateId())).isTrue();
        }
    }

    // ── a row with an empty name and no id (the A1 fix round, critique C1) ──────────────────────────────────────

    /**
     * -13 to -20 carry the same no-violator arm -21 has, and an onFailMessage that names the skip's cause, so a table that still holds a
     * NULL id is skipped by its precondition and never reaches a VALIDATE that scans and raises 23514 at every boot.
     */
    @Test
    void everyContinueValidatorCarriesANoViolatorArmAndANamedCause() throws Exception {
        String xml;
        try (var in = getClass().getClassLoader().getResourceAsStream(CHANGELOG)) {
            xml = new String(in.readAllBytes(), java.nio.charset.StandardCharsets.UTF_8);
        }
        List<String[]> all = new ArrayList<>();
        for (Check c : CONTINUE_VALIDATED) {
            all.add(new String[] {c.validateId(), c.table(), c.idColumn()});
        }
        all.add(new String[] {QUEUE_VALIDATE, "aspect_extraction_queue", "collection_id"});
        for (String[] v : all) {
            int a = xml.indexOf("<changeSet id=\"" + v[0] + "\"");
            assertThat(a).as("%s is in the changelog", v[0]).isGreaterThanOrEqualTo(0);
            String seg = xml.substring(a, xml.indexOf("</changeSet>", a));
            String pre = seg.substring(seg.indexOf("<preConditions"), seg.indexOf("</preConditions>"));
            // the retired queue's arm is dynamic (a plain SELECT of an absent table fails to parse); every other table's is a NOT EXISTS
            assertThat(pre).as("%s: the no-violator arm", v[0])
                .contains(v[0].equals(QUEUE_VALIDATE)
                    ? "FROM nexus." + v[1] + " WHERE " + v[2] + " IS NULL'"
                    : "NOT EXISTS (SELECT 1 FROM nexus." + v[1] + " WHERE " + v[2] + " IS NULL)");
            assertThat(pre).as("%s: the cause is named", v[0]).contains("onFailMessage=\"vectors-088 id NOT NULL validation skipped").contains("NULL id");
        }
    }

    /**
     * ('' , NULL) is allowed by the P3.1 NAME_ID CHECK and refused by this one, so a row that predates the CHECK keeps it NOT VALID, cannot
     * be updated, and its changeset is skipped by the precondition, unrecorded, at every boot. The boot signal names the CHECK while it is
     * open and stops naming it once the row is gone and the next boot validates it.
     */
    @Test
    void aBlankNameRowWithNoId_keepsTheCheckNotValid_isSkippedByTheArm_andIsNamedByTheBootSignal() throws Exception {
        try (Fixture f = Fixture.fresh()) {
            DSLContext ctx = f.superuser();
            Check c = CONTINUE_VALIDATED.get(0);   // document_aspects
            ctx.alterTable(DOCUMENT_ASPECTS).dropConstraint(c.constraint()).execute();
            ctx.set(DSL.name("session_replication_role"), DSL.inline("replica")).execute();
            ctx.insertInto(DOCUMENT_ASPECTS)   // the P3.1 NAME_ID CHECK admits it: NULLIF('', '') IS NULL = (id IS NULL)
                .set(DOCUMENT_ASPECTS.TENANT_ID, "p41blank").set(DOCUMENT_ASPECTS.COLLECTION, "")
                .set(DOCUMENT_ASPECTS.SOURCE_PATH, "/blank.md").set(DOCUMENT_ASPECTS.EXTRACTED_AT, OffsetDateTime.now())
                .set(DOCUMENT_ASPECTS.MODEL_VERSION, "v").set(DOCUMENT_ASPECTS.EXTRACTOR_NAME, "x").set(DOCUMENT_ASPECTS.DOC_ID, "blank1")
                .set(DOCUMENT_ASPECTS.SOURCE_URI, "chroma://blank/blank.md")
                .execute();
            ctx.set(DSL.name("session_replication_role"), DSL.inline("origin")).execute();
            replay(f, c.addId());   // the CHECK again, NOT VALID
            completeMove(ctx, c.stampLabel());

            assertThatCode(() -> SchemaMigrator.migrate(f.adminDs)).doesNotThrowAnyException();
            assertThat(PgCatalogProbes.constraintValidated(ctx, c.constraint())).as("never validates while the row stays").isFalse();
            assertThat(recorded(ctx, c.validateId())).as("skipped by the arm, unrecorded, retried each boot").isFalse();
            assertThatCode(() -> ctx.update(DOCUMENT_ASPECTS).set(DOCUMENT_ASPECTS.MODEL_VERSION, "w")
                .where(DOCUMENT_ASPECTS.TENANT_ID.eq("p41blank")).execute())
                .as("a NOT VALID CHECK still applies to a new version of the row: it cannot be updated").hasMessageContaining(c.constraint());

            List<String> warns = new ArrayList<>();
            List<IdNotNullSignal.Check> open = capture(warns, () -> IdNotNullSignal.warnAtBoot(ctx));
            assertThat(open.stream().map(IdNotNullSignal.Check::label)).as("the signal names the open CHECK")
                .contains("document_aspects." + c.constraint());
            assertThat(warns).as("one WARN").hasSize(1);
            assertThat(warns.get(0)).contains("event=rdr229_id_not_null_check_not_valid").contains("document_aspects." + c.constraint());

            ctx.deleteFrom(DOCUMENT_ASPECTS).where(DOCUMENT_ASPECTS.TENANT_ID.eq("p41blank")).execute();
            assertThatCode(() -> SchemaMigrator.migrate(f.adminDs)).doesNotThrowAnyException();
            assertThat(PgCatalogProbes.constraintValidated(ctx, c.constraint())).as("row gone: the next boot validates").isTrue();
            warns.clear();
            List<IdNotNullSignal.Check> after = capture(warns, () -> IdNotNullSignal.warnAtBoot(ctx));
            assertThat(after.stream().map(IdNotNullSignal.Check::label)).doesNotContain("document_aspects." + c.constraint());
        }
    }

    @Test
    void theBootSignalListsOnlyChecksThatExistAndAreNotValid_andIsSilentWhenEveryOneIsValid() throws Exception {
        try (Fixture f = Fixture.fresh()) {
            DSLContext ctx = f.superuser();
            assertThat(IdNotNullSignal.checks()).as("the list is the eleven").hasSize(11);
            // a fresh install: the ten tables carry the CHECK NOT VALID; the retired queue is absent on a fresh install
            List<IdNotNullSignal.Check> fresh = IdNotNullSignal.notValid(ctx);
            assertThat(fresh.stream().map(IdNotNullSignal.Check::constraint))
                .containsExactlyInAnyOrderElementsOf(concat(CHUNK_FAMILY, CONTINUE_VALIDATED).stream().map(Check::constraint).toList());
            for (Check c : concat(CHUNK_FAMILY, CONTINUE_VALIDATED)) {
                PgContainerHelper.validateConstraintStandalone(f.superuserConnection(), DSL.table(DSL.name("nexus", c.table())), c.constraint());
            }
            List<String> warns = new ArrayList<>();
            assertThat(capture(warns, () -> IdNotNullSignal.warnAtBoot(ctx))).isEmpty();
            assertThat(warns).as("nothing open, nothing logged").isEmpty();
        }
    }

    private static List<IdNotNullSignal.Check> capture(List<String> warns, java.util.function.Supplier<List<IdNotNullSignal.Check>> body) {
        var logger = (ch.qos.logback.classic.Logger) org.slf4j.LoggerFactory.getLogger(IdNotNullSignal.class);
        var appender = new ch.qos.logback.core.read.ListAppender<ch.qos.logback.classic.spi.ILoggingEvent>();
        appender.start();
        logger.addAppender(appender);
        try {
            return body.get();
        } finally {
            logger.detachAppender(appender);
            appender.list.stream().filter(e -> e.getLevel() == ch.qos.logback.classic.Level.WARN)
                .forEach(e -> warns.add(e.getFormattedMessage()));
        }
    }

    // ── the registry's CHECK ───────────────────────────────────────────────────────────────────────────────────

    /**
     * The install this changeset is for: vectors-068-19 added the CHECK NOT VALID and no validation ran (a row violated it then, or the
     * stamp move has not finished). The CHECK is taken off to write the violator, and put back NOT VALID by a replay of 068-19's own text.
     */
    @Test
    void theRegistryCheckIsValidatedByAContinueChangesetOnceTheStampLabelHasCompleted_andSkippedWhileARowViolates() throws Exception {
        try (Fixture f = Fixture.fresh()) {
            DSLContext ctx = f.superuser();
            ctx.alterTable(CATALOG_COLLECTIONS).dropConstraint(REGISTRY_CHECK).execute();
            PgContainerHelper.insertCollection(ctx, "p41idnn", "docs__live");
            ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY, "docs__gone")
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq("p41idnn")).execute();
            ctx.update(CATALOG_COLLECTIONS).setNull(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq("p41idnn")).execute();
            replay(f, "db/changelog/vectors-068-collection-id-expand.xml", "vectors-068-19");
            assertThat(PgCatalogProbes.constraintValidated(ctx, REGISTRY_CHECK)).as("premise: back, NOT VALID").isFalse();

            completeMove(ctx, REGISTRY_STAMP);
            assertThatCode(() -> SchemaMigrator.migrate(f.adminDs)).doesNotThrowAnyException();
            assertThat(PgCatalogProbes.constraintValidated(ctx, REGISTRY_CHECK)).as("a row violates: skipped").isFalse();
            assertThat(recorded(ctx, REGISTRY_VALIDATE)).as("unrecorded").isFalse();

            ctx.deleteFrom(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.TENANT_ID.eq("p41idnn")).execute();
            ctx.update(DATA_MOVES).setNull(DATA_MOVES.COMPLETED_AT).where(DATA_MOVES.LABEL.eq(REGISTRY_STAMP)).execute();
            assertThatCode(() -> SchemaMigrator.migrate(f.adminDs)).doesNotThrowAnyException();
            assertThat(PgCatalogProbes.constraintValidated(ctx, REGISTRY_CHECK)).as("label open: still waiting").isFalse();
            completeMove(ctx, REGISTRY_STAMP);
            assertThatCode(() -> SchemaMigrator.migrate(f.adminDs)).doesNotThrowAnyException();
            assertThat(PgCatalogProbes.constraintValidated(ctx, REGISTRY_CHECK)).as("label complete, no violator: validated").isTrue();
            assertThat(recorded(ctx, REGISTRY_VALIDATE)).isTrue();
        }
    }

    // ── the retired queue, where it exists ──────────────────────────────────────────────────────────────────────

    @Test
    void whereTheRetiredQueueExistsItGetsTheCheckAndIsValidatedAfterItsStampLabel() throws Exception {
        PostgreSQLContainer<?> pg = PgContainerHelper.startEmptyDatabase();
        try {
            try (Connection su = pg.createConnection("")) {
                PgContainerHelper.bootstrapNonSuperuserOwner(su, ADMIN_ROLE, ADMIN_PASS);
            }
            try (HikariDataSource adminDs = adminPool(pg)) {
                migrateUpTo(adminDs, "vectors-088-1");
                try (Connection owner = adminDs.getConnection()) {   // the migrating role owns the kept table, as production's does
                    owner.setAutoCommit(true);
                    DSLContext ctx = DSL.using(owner, SQLDialect.POSTGRES);
                    ctx.createTable(DSL.name("nexus", "aspect_extraction_queue"))
                        .column("tenant_id", org.jooq.impl.SQLDataType.CLOB.nullable(false))
                        .column("collection", org.jooq.impl.SQLDataType.CLOB.nullable(false))
                        .column("collection_id", org.jooq.impl.SQLDataType.BIGINT).execute();
                    // a row with an empty name and no id, written before the CHECK exists (the legacy shape the arm of -20 is for)
                    ctx.insertInto(DSL.table(DSL.name("nexus", "aspect_extraction_queue")))
                        .columns(DSL.field(DSL.name("tenant_id"), String.class), DSL.field(DSL.name("collection"), String.class))
                        .values("p41q", "").execute();
                }
                assertThatCode(() -> SchemaMigrator.migrate(adminDs)).doesNotThrowAnyException();
                try (Connection su = pg.createConnection("")) {
                    su.setAutoCommit(true);
                    DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
                    assertThat(PgCatalogProbes.constraintDefinitionsIn(ctx, List.of("nexus")))
                        .anyMatch(d -> d.table().equals("aspect_extraction_queue") && d.conname().equals(QUEUE_CHECK)
                            && d.definition().startsWith("CHECK ((collection_id IS NOT NULL))"));
                    assertThat(PgCatalogProbes.constraintValidated(ctx, QUEUE_CHECK)).isFalse();
                    assertThat(recorded(ctx, QUEUE_VALIDATE)).as("the stamp label is open (never registered: the table was absent then)").isFalse();
                    var copy = ctx.selectFrom(DATA_MOVES).where(DATA_MOVES.LABEL.eq("rdr229-stamp-document_aspects")).fetchOne().copy();
                    copy.setLabel("rdr229-stamp-aspect_extraction_queue");
                    copy.setDrivingTable("aspect_extraction_queue");
                    copy.setCompletedAt(OffsetDateTime.now());
                    ctx.insertInto(DATA_MOVES).set(copy).execute();
                    assertThatCode(() -> SchemaMigrator.migrate(adminDs)).doesNotThrowAnyException();
                    assertThat(PgCatalogProbes.constraintValidated(ctx, QUEUE_CHECK)).as("a ('' , NULL) row: skipped by the arm").isFalse();
                    assertThat(recorded(ctx, QUEUE_VALIDATE)).as("unrecorded, retried at every boot").isFalse();
                    ctx.deleteFrom(DSL.table(DSL.name("nexus", "aspect_extraction_queue"))).execute();
                    assertThatCode(() -> SchemaMigrator.migrate(adminDs)).doesNotThrowAnyException();
                    assertThat(PgCatalogProbes.constraintValidated(ctx, QUEUE_CHECK)).isTrue();
                    assertThat(recorded(ctx, QUEUE_VALIDATE)).isTrue();
                }
            }
        } finally {
            pg.stop();
        }
    }

    // ── fixtures ────────────────────────────────────────────────────────────────────────────────────────────────

    /** A fresh install migrated by a non-superuser owner (the production migration role's shape). */
    static final class Fixture implements AutoCloseable {
        final PostgreSQLContainer<?> pg;
        final HikariDataSource adminDs;
        private Connection su;

        private Fixture(PostgreSQLContainer<?> pg, HikariDataSource adminDs) {
            this.pg = pg;
            this.adminDs = adminDs;
        }

        static Fixture fresh() throws Exception {
            PostgreSQLContainer<?> pg = PgContainerHelper.startEmptyDatabase();
            try (Connection s = pg.createConnection("")) {
                PgContainerHelper.bootstrapNonSuperuserOwner(s, ADMIN_ROLE, ADMIN_PASS);
            }
            HikariDataSource ds = adminPool(pg);
            SchemaMigrator.migrate(ds);
            return new Fixture(pg, ds);
        }

        DSLContext superuser() throws Exception {
            if (su == null) {
                su = pg.createConnection("");
                su.setAutoCommit(true);
            }
            return DSL.using(su, SQLDialect.POSTGRES);
        }

        Connection superuserConnection() throws Exception {
            superuser();
            return su;
        }

        @Override
        public void close() throws Exception {
            if (su != null) su.close();
            adminDs.close();
            pg.stop();
        }
    }

    private static HikariDataSource adminPool(PostgreSQLContainer<?> pg) {
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(ADMIN_ROLE);
        cfg.setPassword(ADMIN_PASS);
        cfg.setMaximumPoolSize(2);
        cfg.setPoolName("nexus-admin-p41idnn");
        return new HikariDataSource(cfg);
    }

    private static void replay(Fixture f, String changesetId) throws Exception {
        replay(f, CHANGELOG, changesetId);
    }

    private static void replay(Fixture f, String changelog, String changesetId) throws Exception {
        PgContainerHelper.replayChangeset(f.superuserConnection(), changelog, changesetId);
    }

    private static void migrateUpTo(HikariDataSource ds, String changesetId) throws Exception {
        try (Connection conn = ds.getConnection()) {
            Database database = DatabaseFactory.getInstance().findCorrectDatabaseImplementation(new JdbcConnection(conn));
            try (Liquibase liquibase = new Liquibase(MASTER_CHANGELOG, new ClassLoaderResourceAccessor(), database)) {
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

    /** The worker's part: the stamp label completes. */
    private static void completeMove(DSLContext ctx, String label) {
        ctx.update(DATA_MOVES).set(DATA_MOVES.COMPLETED_AT, OffsetDateTime.now())
            .where(DATA_MOVES.LABEL.eq(label)).and(DATA_MOVES.COMPLETED_AT.isNull()).execute();
        assertThat(ctx.fetchCount(DATA_MOVES, DATA_MOVES.LABEL.eq(label).and(DATA_MOVES.COMPLETED_AT.isNotNull())))
            .as("the move %s is registered and completed", label).isEqualTo(1);
    }

    private static boolean recorded(DSLContext ctx, String changesetId) {
        return ctx.fetchExists(DSL.selectOne().from(DSL.table(DSL.name("public", "databasechangelog")))
            .where(DSL.field(DSL.name("id"), String.class).eq(changesetId)));
    }

    @SafeVarargs
    private static <T> List<T> concat(List<T>... lists) {
        List<T> out = new ArrayList<>();
        for (List<T> l : lists) {
            out.addAll(l);
        }
        return out;
    }
}
