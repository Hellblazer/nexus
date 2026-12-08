// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNK_ORPHANED_AT;
import static dev.nexus.service.jooq.nexus.Tables.TOPIC_ASSIGNMENTS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.db.CollectionIds;
import org.jooq.Field;
import org.jooq.Record;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

import java.sql.Connection;
import java.time.OffsetDateTime;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CopyOnWriteArrayList;

/**
 * RDR-229 P4.1 step 0, A1 (nexus-p2m1x.35, P41-A1): the two chunk-family tables' id NOT NULL CHECKs ({@code chunk_orphaned_at_collection_id_not_null},
 * {@code catalog_document_chunks_collection_id_not_null}) are validated by a registered data move, modelled on {@code vectors-072-11..17}: the
 * CONTINUE-chunks lint refuses a chunk-family table in a CONTINUE changeset, so the validation is a move's {@code on_complete}. The move re-stamps
 * the rows still without an id (the stamp move's own template, word for word), and its {@code on_complete} validates the CHECK only when no row of the
 * table still lacks an id. Run here by the engine's worker over the SHIPPED registry rows (as {@code NoteUriResidueRepairMovesIntegrationTest} does).
 */
class Rdr229P41IdNotNullMovesIntegrationTest extends DataMoveIntegrationBase {

    static final String CHANGELOG = "db/changelog/vectors-088-rdr229-p41-id-not-null.xml";
    static final String TENANT = "p41idnn-move";
    static final String NAME = "docs__p41idnn__minilm-l6-v2-384__v1";
    static final byte[] CHASH = new byte[] {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32};
    private static final org.jooq.Table<?> MOVES = DSL.table(DSL.name("nexus", "data_moves"));
    private static final Field<String> LABEL_F = DSL.field(DSL.name("label"), String.class);

    /** table to (move label, adding changeset, NAME_ID changeset, NAME_ID constraint, registering changeset). */
    record Target(String table, String label, String addId, String expandId, String expandFile, String nameIdCheck, String check, String registeredBy) { }

    static final List<Target> TARGETS = List.of(
        new Target("chunk_orphaned_at", "rdr229-p41-idnn-chunk_orphaned_at", "vectors-088-1", "vectors-068-6",
            "db/changelog/vectors-068-collection-id-expand.xml", "chunk_orphaned_at_collection_id_check",
            "chunk_orphaned_at_collection_id_not_null", "vectors-088-11"),
        new Target("catalog_document_chunks", "rdr229-p41-idnn-catalog_document_chunks", "vectors-088-2", "vectors-068-5",
            "db/changelog/vectors-068-collection-id-expand.xml", "catalog_document_chunks_collection_id_check",
            "catalog_document_chunks_collection_id_not_null", "vectors-088-12"),
        // A1 round 2: topic_assignments is chunk family too (a foreign key into nexus.chunks), so its CHECK is a move as well
        new Target("topic_assignments", "rdr229-p41-idnn-topic_assignments", "vectors-088-22", "vectors-068-7",
            "db/changelog/vectors-068-collection-id-expand.xml", "topic_assignments_source_collection_id_check",
            "topic_assignments_source_collection_id_not_null", "vectors-088-23"));

    /** What the migration registered, read before the first scenario empties the registry. */
    private static final Map<String, Record> shipped = new LinkedHashMap<>();

    @BeforeAll
    void readWhatTheMigrationRegistered() {
        for (Target t : TARGETS) {
            shipped.put(t.table(), ctx().select().from(MOVES).where(LABEL_F.eq(t.label())).fetchOne());
        }
    }

    /**
     * The base's reset emptied the registry; the move under test goes back in exactly as the changeset registered it, ALONE: a worker
     * cycle runs every open move, and the other table's move would otherwise complete over an empty table before its own scenario plants a row.
     */
    private void registerOnly(Target t) {
        for (Target any : TARGETS) {
            for (String run : DataMoveRuns.activeRunLabels(ctx(), any.label())) {
                DataMoveRuns.archive(ctx(), run);
            }
            ctx().deleteFrom(MOVES).where(LABEL_F.eq(any.label())).execute();
        }
        Record r = shipped.get(t.table());
        assertThat(r).as("the migration registered " + t.label()).isNotNull();
        ctx().insertInto(MOVES)
            .columns(LABEL_F, DSL.field(DSL.name("template"), String.class),
                DSL.field(DSL.name("driving_schema"), String.class), DSL.field(DSL.name("driving_table"), String.class),
                DSL.field(DSL.name("chunk_size"), Integer.class), DSL.field(DSL.name("sleep_ms"), Integer.class),
                DSL.field(DSL.name("statement_timeout_ms"), Integer.class),
                DSL.field(DSL.name("verification"), String.class), DSL.field(DSL.name("on_complete"), String.class),
                DSL.field(DSL.name("changeset_id"), String.class))
            .values(r.get("label", String.class), r.get("template", String.class), r.get("driving_schema", String.class),
                r.get("driving_table", String.class), r.get("chunk_size", Integer.class), r.get("sleep_ms", Integer.class),
                r.get("statement_timeout_ms", Integer.class), r.get("verification", String.class),
                r.get("on_complete", String.class), r.get("changeset_id", String.class))
            .execute();
        for (Target any : TARGETS) {   // an earlier scenario's rows reference the registry rows that go next
            ctx().deleteFrom(table("nexus", any.table())).where(TENANT_ID.eq(TENANT)).execute();
        }
        ctx().deleteFrom(table("nexus", "catalog_collections")).where(TENANT_ID.eq(TENANT)).execute();
    }

    // ── what the changeset registered ────────────────────────────────────────────────────────────────────

    @Test
    void theMigrationRegistersOneMovePerChunkFamilyTable_withTheStampTemplateAndAValidatingOnComplete() {
        for (Target t : TARGETS) {
            Record r = shipped.get(t.table());
            assertThat(r.get("driving_schema", String.class)).isEqualTo("nexus");
            assertThat(r.get("driving_table", String.class)).isEqualTo(t.table());
            assertThat(r.get("changeset_id", String.class)).isEqualTo(t.registeredBy());
            assertThat(r.get("on_complete", String.class)).as("%s validates its CHECK", t.label())
                .contains("VALIDATE CONSTRAINT " + t.check()).contains("'nexus." + t.table() + "'::pg_catalog.regclass");
            assertThat(r.get("template", String.class)).as("the re-stamp: ids set from the registry by name, where still NULL")
                .contains("SET " + (t.table().equals("topic_assignments") ? "source_collection_id" : "collection_id") + " = COALESCE(");
            assertThat(r.get("completed_at")).as("open: the worker has not run it").isNull();
        }
    }

    // ── the move run by the worker ───────────────────────────────────────────────────────────────────────

    @Test
    void anUnstampedRowIsStampedByTheMoveAndTheCheckIsValidatedByItsOnComplete() throws Exception {
        for (Target t : TARGETS) {
            registerOnly(t);
            collectionAndUnstampedRow(t);
            assertThat(PgCatalogProbes.constraintValidated(ctx(), t.check())).as("%s starts NOT VALID", t.check()).isFalse();

            var seen = new CopyOnWriteArrayList<FailureHandler.Failure>();
            workUntilIdle(finishingWorker(seen));

            assertThat(seen).as("%s: no failure", t.table()).isEmpty();
            assertThat(completedAt(t.label())).as("%s completed", t.label()).isNotNull();
            assertThat(unstamped(t)).as("%s: the row has its id", t.table()).isZero();
            assertThat(PgCatalogProbes.constraintValidated(ctx(), t.check())).as("%s validated by the on_complete", t.check()).isTrue();
        }
    }

    /** A row with a name no registry row carries cannot be stamped: the move completes and leaves the CHECK NOT VALID (never a failed move). */
    @Test
    void aRowThatCannotBeStampedLeavesTheCheckNotValid_andTheMoveStillCompletes() throws Exception {
        for (Target t : TARGETS) {
            registerOnly(t);
            unstampedRowWithoutRegistryRow(t);
            var seen = new CopyOnWriteArrayList<FailureHandler.Failure>();
            workUntilIdle(finishingWorker(seen));

            assertThat(seen).as("%s: no failure", t.table()).isEmpty();
            assertThat(completedAt(t.label())).as("%s completed", t.label()).isNotNull();
            assertThat(unstamped(t)).as("%s: the orphan row is still without an id", t.table()).isEqualTo(1);
            assertThat(PgCatalogProbes.constraintValidated(ctx(), t.check())).as("%s stays NOT VALID: a row violates it", t.check()).isFalse();
        }
    }

    /**
     * A1 round 2: a row that cannot be stamped holds the CHECK NOT VALID (above), and once it is removed the CHECK validates: the move, registered
     * again, completes and its on_complete validates it. The planted row is the only thing that was in the way.
     */
    @Test
    void theCheckValidatesOnceTheUnstampableRowIsRemoved() throws Exception {
        for (Target t : TARGETS) {
            registerOnly(t);
            unstampedRowWithoutRegistryRow(t);
            var seen = new CopyOnWriteArrayList<FailureHandler.Failure>();
            workUntilIdle(finishingWorker(seen));
            assertThat(PgCatalogProbes.constraintValidated(ctx(), t.check())).as("premise: %s NOT VALID while the row is there", t.check()).isFalse();

            ctx().deleteFrom(table("nexus", t.table())).where(TENANT_ID.eq(TENANT)).execute();
            registerOnly(t);
            workUntilIdle(finishingWorker(seen));

            assertThat(seen).as("%s: no failure", t.table()).isEmpty();
            assertThat(PgCatalogProbes.constraintValidated(ctx(), t.check())).as("%s validated once the row is gone", t.check()).isTrue();
        }
    }

    // ── no index builder is ended (the A1 fix round, review S5) ───────────────────────────────────────────────

    /**
     * The two moves are chunk-family by their driving table, so the finisher would end the in-flight index builders before a VALIDATE that
     * conflicts with none of them (a CHECK of catalog_document_chunks or chunk_orphaned_at takes SHARE UPDATE EXCLUSIVE on that table only, never on
     * a chunk leaf). They are exempt, as the name-key drop is (Sam, 2026-11-23: wait, do not end): the builder named as the pool's is still there
     * after the completion.
     */
    @Test
    void theCompletionOfAnIdNotNullMoveEndsNoIndexBuilder() throws Exception {
        for (Target t : TARGETS) {
            registerOnly(t);
            collectionAndUnstampedRow(t);
            var props = new java.util.Properties();
            props.setProperty("user", ADMIN);
            props.setProperty("password", ADMIN_PASSWORD);
            props.setProperty("ApplicationName", "nexus-pci-builder-p41idnn-" + t.table());
            try (Connection builder = java.sql.DriverManager.getConnection(pg.getJdbcUrl(), props)) {
                builder.setAutoCommit(false);
                DSL.using(builder, org.jooq.SQLDialect.POSTGRES).select(DSL.one()).from(table("nexus", "chunks")).forShare().fetch();

                var seen = new CopyOnWriteArrayList<FailureHandler.Failure>();
                workUntilIdle(finishingWorker(seen));

                assertThat(seen).as("%s: no failure", t.table()).isEmpty();
                assertThat(completedAt(t.label())).as("%s completed", t.label()).isNotNull();
                assertThat(PgCatalogProbes.constraintValidated(ctx(), t.check())).as("%s validated", t.check()).isTrue();
                assertThat(builder.isValid(2)).as("%s: the in-flight builder was not ended", t.label()).isTrue();
            }
        }
    }

    @Test
    void theIdNotNullMovesAreChunkFamilyButEndNoBuilderAndWaitForNone() {
        for (Target t : TARGETS) {
            registerOnly(t);
            DataMove m = DataMoveRegistry.reload(ctx(), t.label()).orElseThrow();
            assertThat(ChunkFamily.touches(m)).as("non-vacuity: %s is chunk-family by its driving table", t.label()).isTrue();
            assertThat(ChunkFamily.endsIndexBuilds(m)).as("%s ends no builder", t.label()).isFalse();
            assertThat(ChunkFamily.waitsForIndexBuilds(m)).as("it needs no wait either: its VALIDATE conflicts with no build").isFalse();
        }
    }

    /**
     * The exemption names the three moves one by one: a move registered later under the same label prefix is a chunk-family move like any other and
     * its completion ends the in-flight builders (the A1 round 2 low item: a prefix match would have exempted it unread).
     */
    @Test
    void aLabelUnderThePrefixThatIsNotOneOfTheThreeIsNotExempt() {
        registerOnly(TARGETS.get(0));
        DataMove m = DataMoveRegistry.reload(ctx(), TARGETS.get(0).label()).orElseThrow();
        assertThat(ChunkFamily.endsIndexBuilds(m)).as("premise: the named move is exempt").isFalse();
        DataMove sibling = new DataMove("rdr229-p41-idnn-someone_elses_table", m.template(), m.drivingSchema(), m.drivingTable(), m.chunkSize(),
            m.sleepMs(), m.statementTimeoutMs(), m.verification(), m.onComplete(), m.registeredAt(), m.pausedAt(), m.pausedBy(),
            m.transientRetries(), m.lastTransientAt(), m.lastTransient(), m.verifyStatementTimeoutMs());
        assertThat(ChunkFamily.endsIndexBuilds(sibling)).as("same prefix, same driving table, no decision: it ends builders").isTrue();
        assertThat(ChunkFamily.ID_NOT_NULL_LABELS).containsExactlyInAnyOrderElementsOf(TARGETS.stream().map(Target::label).toList());
    }

    // ── the fixture ──────────────────────────────────────────────────────────────────────────────────────

    /** Puts {@code t}'s CHECK back NOT VALID (a validated one, or the NAME_ID one, would refuse the planted row). */
    private void takeChecksOff(Target t) {
        ctx().alterTable(table("nexus", t.table())).dropConstraintIfExists(t.check()).execute();
        ctx().alterTable(table("nexus", t.table())).dropConstraintIfExists(t.nameIdCheck()).execute();
    }

    private void putChecksBack(Target t) throws Exception {
        PgContainerHelper.replayChangeset(su, t.expandFile(), t.expandId());   // the NAME_ID CHECK, NOT VALID, as P3.1 added it
        PgContainerHelper.replayChangeset(su, CHANGELOG, t.addId());
        assertThat(PgCatalogProbes.constraintValidated(ctx(), t.check())).as("premise: %s NOT VALID", t.check()).isFalse();
    }

    private void collectionAndUnstampedRow(Target t) throws Exception {
        PgContainerHelper.insertCollection(ctx(), TENANT, NAME);
        plant(t, NAME);
    }

    private void unstampedRowWithoutRegistryRow(Target t) throws Exception {
        plant(t, "docs__nobody__minilm-l6-v2-384__v1");
    }

    /** A row with its name and no id: how every row stood before P3.1's stamp. */
    private void plant(Target t, String name) throws Exception {
        takeChecksOff(t);
        ctx().set(DSL.name("session_replication_role"), DSL.inline("replica")).execute();
        try {
            if (t.table().equals("topic_assignments")) {
                ctx().insertInto(TOPIC_ASSIGNMENTS).set(TOPIC_ASSIGNMENTS.TENANT_ID, TENANT).set(TOPIC_ASSIGNMENTS.DOC_ID, CHASH)
                    .set(TOPIC_ASSIGNMENTS.TOPIC_ID, 1L).set(TOPIC_ASSIGNMENTS.ASSIGNED_BY, "centroid")
                    .set(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION, name).set(TOPIC_ASSIGNMENTS.EMBEDDING_MODEL, "minilm-l6-v2-384").execute();
            } else if (t.table().equals("chunk_orphaned_at")) {
                ctx().insertInto(CHUNK_ORPHANED_AT).set(CHUNK_ORPHANED_AT.TENANT_ID, TENANT).set(CHUNK_ORPHANED_AT.COLLECTION, name)
                    .set(CHUNK_ORPHANED_AT.CHASH, CHASH).set(CHUNK_ORPHANED_AT.EMBEDDING_MODEL, "minilm-l6-v2-384")
                    .set(CHUNK_ORPHANED_AT.ORPHANED_AT, OffsetDateTime.now()).execute();
            } else {
                ctx().insertInto(CATALOG_DOCUMENT_CHUNKS).set(CATALOG_DOCUMENT_CHUNKS.TENANT_ID, TENANT)
                    .set(CATALOG_DOCUMENT_CHUNKS.DOC_ID, "1.1.1").set(CATALOG_DOCUMENT_CHUNKS.POSITION, 0)
                    .set(CATALOG_DOCUMENT_CHUNKS.CHASH, CHASH).set(CATALOG_DOCUMENT_CHUNKS.CHUNK_INDEX, 0)
                    .set(CATALOG_DOCUMENT_CHUNKS.EMBEDDING_MODEL, "minilm-l6-v2-384").set(CATALOG_DOCUMENT_CHUNKS.COLLECTION, name).execute();
            }
        } finally {
            ctx().set(DSL.name("session_replication_role"), DSL.inline("origin")).execute();
        }
        putChecksBack(t);
    }

    private int unstamped(Target t) {
        String idColumn = t.table().equals("topic_assignments") ? "source_collection_id" : "collection_id";
        return ctx().fetchCount(table("nexus", t.table()), TENANT_ID.eq(TENANT).and(DSL.field(DSL.name(idColumn)).isNull()));
    }

    private DataMoveWorker finishingWorker(List<FailureHandler.Failure> seen) {
        return worker(installed(), null, f -> {
            seen.add(f);
            return FailureHandler.Disposition.blocked(f.detail());
        }, new VerifyingFinisher());
    }

    private void workUntilIdle(DataMoveWorker w) {
        for (int i = 0; i < 6; i++) {
            if (w.runCycle() == 0) return;
        }
        throw new AssertionError("the registry never went idle");
    }

    @SuppressWarnings("unused")
    private static Field<Long> idOf(String name) {
        return CollectionIds.idOf(TENANT, name);
    }

    @SuppressWarnings("unused")
    private Connection connection() {
        return su;
    }
}
