// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNK_ORPHANED_AT;
import static dev.nexus.service.jooq.nexus.Tables.GC_AUDIT;
import static dev.nexus.service.jooq.nexus.Tables.GC_EXPIRE_QUARANTINE;
import static dev.nexus.service.jooq.nexus.Tables.GC_EXPIRE_QUARANTINE_BOUNDED;
import static dev.nexus.service.jooq.nexus.Tables.GC_QUARANTINE_ORPHANS;
import static dev.nexus.service.jooq.nexus.Tables.GC_QUARANTINE_ORPHANS_BOUNDED;
import static dev.nexus.service.jooq.nexus.Tables.GC_QUARANTINE_ORPHANS_FLOORED;
import static dev.nexus.service.jooq.nexus.Tables.GC_RESTORE_REREFERENCED_BOUNDED;
import static dev.nexus.service.jooq.nexus.Tables.QUARANTINE_RESTORE_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.REAPER_EXPIRE_CLIENT_QUARANTINE;
import static dev.nexus.service.jooq.nexus.Tables.REAPER_EXPIRE_QUARANTINE;
import static dev.nexus.service.jooq.nexus.Tables.REAPER_QUARANTINE_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.TOPICS;
import static dev.nexus.service.jooq.nexus.Tables.TOPIC_ASSIGNMENTS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.VectorSeeds;
import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.Chash;
import dev.nexus.service.db.CollectionIds;
import dev.nexus.service.jooq.nexus.Routines;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.JSONB;
import org.jooq.SQLDialect;
import org.jooq.Table;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.jooq.types.YearToSecond;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.TestMethodOrder;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.sql.SQLException;
import java.time.Duration;
import java.time.OffsetDateTime;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;

/**
 * RDR-229 P4.1 Phase C (nexus-p2m1x.35, P41-C): the drop move's REAL {@code on_complete} ({@link P41DropMove#onComplete}) on a store the
 * harness builds the way the engine leaves it ({@link Rdr229PostDropSchemaFixture#bootPreDropStore}: the walk, the stamps, the swap moves, the
 * id twins VALID), seeded under the pre-drop layout, then driven through {@link MoveSql#runOnComplete}. The tests share the one store and run in
 * order: the refusals first (each rolls back, and each asserts the schema is byte for byte what it was), the one real run, then the legs that
 * need the post-step-2 schema. They do not use {@link Rdr229PostDropSchemaFixture#apply}: that is the stand-in this move replaces, and
 * {@link P41DropMoveShapeEqualityIntegrationTest} holds the two shapes together.
 *
 * <p><b>The legs on the real on_complete</b> (Sam's ruling): the three manifest statement triggers (insert, update, delete on
 * {@code catalog_document_chunks}, which plan their body even for a zero-row statement), the five vectors-085 bodies (the chunk arm on
 * {@code (tenant_id, collection_id, chash, embedding_model)}, the registry arm {@code ON CONFLICT (tenant_id, name) WHERE superseded_by_id IS
 * NULL}) with the same label in two tenants, the restores through the manifest key's renamed, IMMEDIATE form, and the expiries.
 *
 * <p>The survivors that write a step-4 table (name column still present until step 4) write the id only; the NAME_ID CHECK holds the pair together
 * through the W-B name-from-id triggers (A3a, vectors-090). Their legs ({@code canary_query_ring_upsert}, {@code catalog_reconcile_commit}), the W-B
 * drop inventory, the owner trigger and the step-5 guard are {@link P41DropMoveStep2LegsIntegrationTest}'s. The time the on_complete
 * took is printed by {@link #theRealOnCompleteRunsAndLosesNoRow} for the record; the 1400 ms bound is confirmed by Phase R, not here.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class P41DropMoveIntegrationTest {

    static final String T = "p41c";
    static final String T2 = "p41d";
    static final String TS = "2026-11-21T00:00:00Z";
    static final String EXPIRES = "2026-12-21T00:00:00Z";
    static final String M768 = "bge-base-en-v15-768";

    private PostgreSQLContainer<?> pg;
    private Connection su;
    private DSLContext ctx;
    private boolean dropped;

    private byte[] heldChunk;
    private byte[] orphanChunk;

    @BeforeAll
    void bootAndSeed() throws Exception {
        pg = BootedSchema.startContainer();
        su = pg.createConnection("");
        Rdr229PostDropSchemaFixture.bootPreDropStore(su);
        ctx = DSL.using(su, SQLDialect.POSTGRES);
        // the baseline, under the pre-drop layout (name and id both written, as the CHECKs require): one collection with a held chunk (manifest
        // row), an orphaned chunk (orphaned_at row), a topic and an assignment on the held chunk
        String c0 = docs("base");
        PgContainerHelper.insertCollection(ctx, T, c0);
        heldChunk = chunk(T, c0, "held", 1, true);
        orphanChunk = chunk(T, c0, "orphan", 90, true);
        document(T, "base.1", c0);
        manifest(T, "base.1", 0, heldChunk, c0, true);
        ctx.insertInto(CHUNK_ORPHANED_AT).set(CHUNK_ORPHANED_AT.TENANT_ID, T).set(CHUNK_ORPHANED_AT.COLLECTION, c0)
            .set(CHUNK_ORPHANED_AT.CHASH, orphanChunk).set(CHUNK_ORPHANED_AT.ORPHANED_AT, OffsetDateTime.now().minusDays(1))
            .set(CHUNK_ORPHANED_AT.EMBEDDING_MODEL, M768).set(CHUNK_ORPHANED_AT.COLLECTION_ID, id(T, c0)).execute();
        long topic = ctx.insertInto(TOPICS).set(TOPICS.TENANT_ID, T).set(TOPICS.LABEL, "p41").set(TOPICS.COLLECTION, c0)
            .set(TOPICS.COLLECTION_ID, id(T, c0)).set(TOPICS.CREATED_AT, OffsetDateTime.now()).returning(TOPICS.ID).fetchOne().getId();
        ctx.insertInto(TOPIC_ASSIGNMENTS).set(TOPIC_ASSIGNMENTS.TENANT_ID, T).set(TOPIC_ASSIGNMENTS.DOC_ID, heldChunk)
            .set(TOPIC_ASSIGNMENTS.TOPIC_ID, topic).set(TOPIC_ASSIGNMENTS.ASSIGNED_BY, "seed").set(TOPIC_ASSIGNMENTS.SIMILARITY, 0.5)
            .set(TOPIC_ASSIGNMENTS.EMBEDDING_MODEL, M768).set(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION, c0)
            .set(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION_ID, id(T, c0)).execute();
    }

    @AfterAll
    void stop() throws Exception {
        if (su != null) {
            su.close();
        }
        if (pg != null) {
            pg.stop();
        }
    }

    // ── 1. the refusals: each plants one condition, expects 55P03 naming it, and finds the schema unchanged ──────────────────────

    @Test
    @Order(1)
    void aMissingChunkOrphanedAtTwinRefusesTheDropWith55P03AndChangesNothing() throws Exception {
        String twin = "idx_chunk_orphaned_at_id_chash_uq";
        assertThat(PgCatalogProbes.indexIsValid(ctx, twin)).as("non-vacuity: the twin is there and valid before the plant").isTrue();
        Table<?> orphaned = DSL.table(DSL.name("nexus", "chunk_orphaned_at"));
        PgContainerHelper.dropIndex(su, "nexus", twin);   // jOOQ renders DROP INDEX without the schema
        assertThat(PgCatalogProbes.indexExists(ctx, "nexus", twin)).as("non-vacuity: the plant dropped the twin").isFalse();
        Throwable failure = null;
        try {
            Map<String, String> before = digest();
            refused("55P03");
            assertThat(lastMessage).contains(twin);
            assertThat(digest()).as("a refused drop changes nothing").isEqualTo(before);
        } catch (Throwable t) {
            failure = t;
        }
        if (!PgCatalogProbes.indexExists(ctx, "nexus", twin)) {
            ctx.createUniqueIndex(DSL.name(twin)).on(orphaned, DSL.field(DSL.name("tenant_id")), DSL.field(DSL.name("collection_id")),
                DSL.field(DSL.name("chash"))).execute();
        }
        if (failure != null) {
            throw new AssertionError(failure);
        }
        assertThat(PgCatalogProbes.indexIsValid(ctx, twin)).as("the twin is back, as it was").isTrue();
    }

    @Test
    @Order(2)
    void anIdKeyWithNoSupportingIndexRefusesTheDropWith55P03AndChangesNothing() throws Exception {
        Table<?> probe = DSL.table(DSL.name("nexus", "p41_probe"));
        ctx.createTable(probe).column("tenant_id", SQLDataType.VARCHAR.nullable(false)).column("collection_id", SQLDataType.BIGINT.nullable(false))
            .constraint(DSL.constraint("p41_probe_collection_id_fk").foreignKey("tenant_id", "collection_id")
                .references(DSL.name("nexus", "catalog_collections"), DSL.name("tenant_id"), DSL.name("collection_id")))
            .execute();
        try {
            Map<String, String> before = digest();
            refused("55P03");
            assertThat(lastMessage).as("the refusal names the unsupported key").contains("p41_probe.p41_probe_collection_id_fk");
            assertThat(digest()).isEqualTo(before);
        } finally {
            ctx.dropTable(probe).execute();
        }
    }

    @Test
    @Order(3)
    void aNamePredicateIndexWithNoIdTwinRefusesTheDropWith55P03AndChangesNothing() throws Exception {
        String c0 = docs("base");
        Table<?> leaf = leafOf(T);
        ctx.createIndex(DSL.name("pci_p41_probe")).on(leaf, DSL.field(DSL.name("tenant_id")))
            .where(DSL.field(DSL.name("collection"), String.class).eq(c0)).execute();
        try {
            Map<String, String> before = digest();
            refused("55P03");
            assertThat(lastMessage).as("the refusal names the index").contains("pci_p41_probe");
            assertThat(digest()).isEqualTo(before);
        } finally {
            PgContainerHelper.dropIndex(su, "nexus", "pci_p41_probe");
        }
    }

    /**
     * Fix round 2, review 54322 F2: the recheck and the registration pass must agree on which name-predicate indexes need an id twin. The pass counts VALID
     * indexes only (an INVALID one, left by a failed CREATE INDEX CONCURRENTLY, serves no query and goes with its column), so the recheck must not refuse on
     * one either: before the fix the pass registered the move and every completion attempt then ended 55P03 "needs an operator" over an index the drop would
     * have taken silently. The drop is run inside a transaction that is rolled back, so the shared store stays pre-drop for the tests that follow.
     */
    @Test
    @Order(3)
    void anInvalidNamePredicateIndexWithNoIdTwinNeitherStopsThePassNorTheDrop() throws Exception {
        String c0 = docs("base");
        Table<?> leaf = leafOf(T);
        ctx.createIndex(DSL.name("pci_p41_invalid")).on(leaf, DSL.field(DSL.name("tenant_id")))
            .where(DSL.field(DSL.name("collection"), String.class).eq(c0)).execute();
        try {
            PgContainerHelper.markIndexInvalid(su, "nexus", "pci_p41_invalid");
            assertThat(PgCatalogProbes.indexIsValid(ctx, "pci_p41_invalid")).as("non-vacuity: the plant left it INVALID").isFalse();
            Map<String, String> before = digest();
            assertThat(P41DropConditions.evaluate(ctx, new P41DropPass.Builds(true, true), false, null).stream().map(P41DropPass.Refusal::cause))
                .as("the pass does not count an INVALID index (non-vacuity for the two sides agreeing)")
                .doesNotContain(P41DropPass.Cause.PCI_NAME_INDEX_WITHOUT_ID_TWIN);

            su.setAutoCommit(false);
            try {
                P41RealDrop.apply(su);   // throws 55P03 naming the index before the fix
                assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection")).as("the drop ran in this transaction").isFalse();
            } finally {
                su.rollback();
                su.setAutoCommit(true);
            }
            assertThat(digest()).as("rolled back: the store is as it was").isEqualTo(before);
        } finally {
            PgContainerHelper.dropIndex(su, "nexus", "pci_p41_invalid");
        }
    }

    @Test
    @Order(4)
    void aDependentViewMakesDropColumnRestrictRefuseAndNothingIsDropped() throws Exception {
        Table<?> view = DSL.table(DSL.name("nexus", "p41_probe_view"));
        ctx.createView(DSL.name("nexus", "p41_probe_view")).as(DSL.select(DSL.field(DSL.name("c", "collection"))).from(DSL.table(DSL.name("nexus", "chunks")).as("c")))
            .execute();   // fails with 42703 if an earlier test already dropped the column: the order of these tests is the design
        try {
            Map<String, String> before = digest();
            refused("2BP01");   // dependent_objects_still_exist: RESTRICT refuses, nothing cascades
            assertThat(digest()).as("every step before the failed DROP COLUMN rolled back with it: the bodies, the views, the keys, the triggers").isEqualTo(before);
            assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection")).isTrue();
            assertThat(PgCatalogProbes.constraintExists(ctx, "fk_catalog_chunks_chunk_id")).as("the id key still has its old name").isTrue();
        } finally {
            ctx.dropView(view).execute();
        }
    }

    /**
     * S1: recheck (b) requires the vectors-088-1 and -2 id CHECKs (chunk_orphaned_at and catalog_document_chunks) to exist and be VALIDATED. The
     * move's two last statements, PRIMARY KEY USING INDEX and SET NOT NULL, skip their scan only because a validated CHECK proves the column; a
     * missing or NOT VALID one would make them scan the table under the move's ACCESS EXCLUSIVE lock.
     */
    static final List<String[]> IDNN_CHECKS = List.of(
        new String[] {"chunk_orphaned_at", "chunk_orphaned_at_collection_id_not_null"},
        new String[] {"catalog_document_chunks", "catalog_document_chunks_collection_id_not_null"});

    @Test
    @Order(5)
    void aMissingIdNotNullCheckRefusesTheDropWith55P03AndChangesNothing() throws Exception {
        for (String[] c : IDNN_CHECKS) {
            assertThat(PgCatalogProbes.constraintValidated(ctx, c[1])).as("non-vacuity: %s is there and validated before the plant", c[1]).isTrue();
            planted(c[0], c[1], false);
        }
    }

    @Test
    @Order(6)
    void aNotValidIdNotNullCheckRefusesTheDropWith55P03AndChangesNothing() throws Exception {
        for (String[] c : IDNN_CHECKS) {
            assertThat(PgCatalogProbes.constraintValidated(ctx, c[1])).as("non-vacuity: %s is validated before the plant", c[1]).isTrue();
            planted(c[0], c[1], true);
        }
    }

    /** Drops {@code check} (re-adding it NOT VALID when {@code notValid}), expects the refusal to name it and change nothing, then restores it VALIDATED. */
    private void planted(String table, String check, boolean notValid) throws Exception {
        Table<?> t = DSL.table(DSL.name("nexus", table));
        ctx.alterTable(t).dropConstraint(DSL.name(check)).execute();
        if (notValid) {
            PgContainerHelper.runSuperuserTestChangelog(su, "db/changelog-test/db.changelog-test-rdr229-p41-readd-idnn-not-valid.xml",
                "databasechangelog_test_p41_idnn", Map.of());
        }
        Throwable failure = null;
        try {
            assertThat(PgCatalogProbes.constraintExists(ctx, check)).as("non-vacuity: the plant left the CHECK %s", notValid ? "NOT VALID" : "missing").isEqualTo(notValid);
            if (notValid) {
                assertThat(PgCatalogProbes.constraintValidated(ctx, check)).as("non-vacuity: the planted CHECK is NOT VALID").isFalse();
            }
            Map<String, String> before = digest();
            refused("55P03");
            assertThat(lastMessage).as("the refusal names the CHECK").contains(check);
            assertThat(digest()).as("a refused drop changes nothing").isEqualTo(before);
        } catch (Throwable x) {
            failure = x;
        }
        if (!PgCatalogProbes.constraintExists(ctx, check)) {
            PgContainerHelper.runSuperuserTestChangelog(su, "db/changelog-test/db.changelog-test-rdr229-p41-readd-idnn-not-valid.xml",
                "databasechangelog_test_p41_idnn", Map.of());
        }
        PgContainerHelper.validateConstraintStandalone(su, t, check);
        if (failure != null) {
            throw new AssertionError(failure);
        }
        assertThat(PgCatalogProbes.constraintValidated(ctx, check)).as("the CHECK is back, validated, as it was").isTrue();
    }

    /**
     * Recheck (b) requires the id twin of topic_assignments' idx_ta_tenant_by_source: {@code idx_ta_tenant_by_source_id}, which {@link IdUniqueIndexPass}
     * builds by CREATE INDEX CONCURRENTLY after boot (a Liquibase changeset does not, so a fresh install has it only once the pass has run). Without it, the
     * name index goes with its column and GET /v1/taxonomy/projection_counts falls back to a table scan. The recheck judges it as the pass's own
     * {@code valid} does: VALID, not unique, no predicate, the spec's key columns in order; and READY, which a build in progress is not.
     */
    static final String TA_TWIN = "idx_ta_tenant_by_source_id";

    @Test
    @Order(7)
    void aMissingTopicAssignmentsIdTwinRefusesTheDropWith55P03AndChangesNothing() throws Exception {
        twinRefused("missing", () -> {
            try {
                PgContainerHelper.dropIndex(su, "nexus", TA_TWIN);
            } catch (Exception e) {
                throw new IllegalStateException(e);
            }
            assertThat(PgCatalogProbes.indexExists(ctx, "nexus", TA_TWIN)).as("non-vacuity: the plant dropped the twin (the pass has not run)").isFalse();
        });
    }

    @Test
    @Order(8)
    void anInvalidTopicAssignmentsIdTwinRefusesTheDropWith55P03AndChangesNothing() throws Exception {
        twinRefused("invalid", () -> {
            PgContainerHelper.markIndexInvalid(su, "nexus", TA_TWIN);
            assertThat(PgCatalogProbes.indexIsValid(ctx, TA_TWIN)).as("non-vacuity: the plant left the twin INVALID").isFalse();
        });
    }

    @Test
    @Order(9)
    void aTopicAssignmentsIdTwinOverTheWrongColumnsRefusesTheDropWith55P03AndChangesNothing() throws Exception {
        twinRefused("wrong columns", () -> {
            try {
                PgContainerHelper.dropIndex(su, "nexus", TA_TWIN);
            } catch (Exception e) {
                throw new IllegalStateException(e);
            }
            buildTaTwin("tenant_id, source_collection_id");
            assertThat(PgCatalogProbes.indexIsValid(ctx, TA_TWIN)).as("non-vacuity: a VALID index of the name stands over other columns").isTrue();
        });
    }

    /** The spec's columns, as {@code IdUniqueIndexPass} builds them (its test seam is package-private; this test shares the package). */
    private String taTwinColumns() {
        return IdUniqueIndexPass.SPECS.stream().filter(s -> s.index().equals(TA_TWIN)).findFirst().orElseThrow().columns();
    }

    private void buildTaTwin(String columns) {
        List<Field<?>> cols = java.util.Arrays.stream(columns.split(",\\s*")).<Field<?>>map(c -> DSL.field(DSL.name(c))).toList();
        ctx.createIndex(DSL.name(TA_TWIN)).on(DSL.table(DSL.name("nexus", "topic_assignments")), cols).execute();
    }

    /** Plants one fault in the twin, expects the refusal to name it and change nothing, then puts the twin back as the pass builds it. */
    private void twinRefused(String what, Runnable plant) throws Exception {
        assertThat(PgCatalogProbes.indexIsValid(ctx, TA_TWIN)).as("non-vacuity: the twin is there and valid before the plant (%s)", what).isTrue();
        Throwable failure = null;
        try {
            plant.run();
            Map<String, String> before = digest();
            refused("55P03");
            assertThat(lastMessage).as("the refusal names the index").contains(TA_TWIN);
            assertThat(digest()).as("a refused drop changes nothing").isEqualTo(before);
        } catch (Throwable t) {
            failure = t;
        }
        if (PgCatalogProbes.indexExists(ctx, "nexus", TA_TWIN)) {
            PgContainerHelper.dropIndex(su, "nexus", TA_TWIN);
        }
        buildTaTwin(taTwinColumns());
        if (failure != null) {
            throw new AssertionError(failure);
        }
        assertThat(PgCatalogProbes.indexIsValid(ctx, TA_TWIN)).as("the twin is back, as the pass builds it").isTrue();
    }

    // ── 2. the real run ─────────────────────────────────────────────────────────────────────────────────────────────────────

    @Test
    @Order(10)
    void theRealOnCompleteRunsAndLosesNoRow() throws Exception {
        Map<String, Integer> before = rowCounts();
        for (String t : List.of("chunks", "catalog_document_chunks", "chunk_orphaned_at", "topic_assignments", "topics", "catalog_documents")) {
            assertThat(before.get(t)).as("non-vacuity: the baseline put a row in %s", t).isGreaterThan(0);
        }
        // a name-predicate pci index WITH its id twin on the tenant's leaf: item 1 admits it; DROP COLUMN then takes the name one, the id one stays
        String c0 = docs("base");
        Table<?> leaf = leafOf(T);
        ctx.createIndex(DSL.name("pci_p41_name")).on(leaf, DSL.field(DSL.name("tenant_id")))
            .where(DSL.field(DSL.name("collection"), String.class).eq(c0)).execute();
        ctx.createIndex(DSL.name("pci_p41_id")).on(leaf, DSL.field(DSL.name("tenant_id")))
            .where(DSL.field(DSL.name("collection_id"), Long.class).eq(DSL.cast(DSL.inline(Long.toString(id(T, c0))), SQLDataType.BIGINT))).execute();   // the builder's form: WHERE collection_id = '<id>'

        long t0 = System.nanoTime();
        su.setAutoCommit(false);
        try {
            P41RealDrop.apply(su);
            su.commit();
        } catch (Exception e) {
            su.rollback();
            throw e;
        } finally {
            su.setAutoCommit(true);
        }
        long elapsedMs = Duration.ofNanos(System.nanoTime() - t0).toMillis();
        dropped = true;
        System.err.println("P41-C on_complete elapsed " + elapsedMs + " ms on the local container (the 1400 ms bound is Phase R's)");

        assertThat(rowCounts()).as("the drop loses no row").isEqualTo(before);
        for (String[] c : new String[][] {{"chunks", "collection"}, {"catalog_document_chunks", "collection"}, {"chunk_orphaned_at", "collection"},
            {"topic_assignments", "source_collection"}}) {
            assertThat(PgCatalogProbes.columnExists(ctx, "nexus", c[0], c[1])).as("%s.%s is gone", c[0], c[1]).isFalse();
        }
        assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "topics", "collection")).as("a step-4 table keeps its name column").isTrue();
        assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "catalog_collections", "superseded_by")).as("the registry keeps superseded_by until step 5").isTrue();
        assertThat(PgCatalogProbes.indexExists(ctx, "nexus", "pci_p41_name")).as("DROP COLUMN took the name-predicate index").isFalse();
        assertThat(PgCatalogProbes.indexExists(ctx, "nexus", "pci_p41_id")).as("its id twin stays").isTrue();
    }

    @Test
    @Order(11)
    void theManifestKeyTakesTheNameKeysNameAndIsDeferrableInitiallyImmediate_theOtherKeysAndTheRowKeysAreAsDesigned() throws Exception {
        requireDropped();
        var fk = PgCatalogProbes.foreignKey(ctx, "nexus", "fk_catalog_chunks_chunk");
        assertThat(fk).as("the manifest's id key is now named fk_catalog_chunks_chunk").isNotNull();
        assertThat(fk.condeferrable()).as("DEFERRABLE: purge_trash and deferManifestChunkFk defer it by name").isTrue();
        assertThat(fk.condeferred()).as("INITIALLY IMMEDIATE").isFalse();
        assertThat(fk.convalidated()).isTrue();
        assertThat(PgCatalogProbes.constraintExists(ctx, "fk_catalog_chunks_chunk_id")).as("the old id-key name is gone").isFalse();
        var def = PgCatalogProbes.constraintDefinitionsIn(ctx, List.of("nexus")).stream()
            .filter(c -> c.conname().equals("fk_catalog_chunks_chunk") && c.table().equals("catalog_document_chunks")).findFirst().orElseThrow();
        assertThat(def.definition()).as("same columns as before: the id key into the chunks id unique key")
            .contains("FOREIGN KEY (tenant_id, collection_id, chash, embedding_model)")
            .contains("REFERENCES nexus.chunks(tenant_id, collection_id, chash, embedding_model)");
        for (String name : List.of("chunk_orphaned_at_chunk_fk", "topic_assignments_chunk_fk")) {
            assertThat(PgCatalogProbes.constraintExists(ctx, name)).as("the name key %s is gone", name).isFalse();
        }
        assertThat(PgCatalogProbes.constraintValidated(ctx, "chunk_orphaned_at_chunk_id_fk")).isTrue();
        assertThat(PgCatalogProbes.constraintValidated(ctx, "topic_assignments_chunk_id_fk")).isTrue();
        assertThat(PgCatalogProbes.constraintCountByType(ctx, "nexus", "chunks", "p")).as("Q1: chunks has no primary key").isZero();
        assertThat(PgCatalogProbes.constraintExists(ctx, "chunks_cid_uq")).as("its id unique key is the row key").isTrue();
        assertThat(PgCatalogProbes.constraintValidated(ctx, "chunks_collection_id_not_null")).isTrue();
        assertThat(PgCatalogProbes.constraintExists(ctx, "idx_chunk_orphaned_at_id_chash_uq")).as("chunk_orphaned_at's key is the twin, under its own name").isTrue();
        assertThat(PgCatalogProbes.constraintCountByType(ctx, "nexus", "chunk_orphaned_at", "p")).isEqualTo(1);
        assertThat(PgCatalogProbes.indexIsValid(ctx, "idx_chunk_orphaned_at_id_chash_uq")).isTrue();
        assertThat(PgCatalogProbes.columnNotNull(ctx, "nexus", "catalog_document_chunks", "collection_id")).isTrue();
    }

    @Test
    @Order(12)
    void theNameFillTriggersAndTheirSevenFunctionsAreGone() throws Exception {
        requireDropped();
        for (String fn : List.of("catalog_document_chunks_name_from_chunk", "chunk_orphaned_at_name_from_chunk", "topic_assignments_name_from_chunk",
            "chunks_name_from_id", "catalog_document_chunks_name_from_id", "chunk_orphaned_at_name_from_id", "topic_assignments_name_from_id")) {
            assertThat(PgCatalogProbes.routineExists(ctx, "nexus", fn)).as("%s is dropped", fn).isFalse();
        }
        Table<?> triggers = DSL.table(DSL.name("information_schema", "triggers"));
        var names = ctx.selectDistinct(DSL.field(DSL.name("trigger_name"), String.class)).from(triggers)
            .where(DSL.field(DSL.name("trigger_schema"), String.class).eq("nexus")).fetch(0, String.class);
        assertThat(names).as("non-vacuity: the manifest's statement triggers are read").contains("trg_catalog_chunks_stamp_on_delete",
            "trg_catalog_chunks_stamp_on_update", "trg_catalog_chunks_clear_orphan_on_insert");
        assertThat(names).as("no name-fill trigger of the four tables is left").noneMatch(n -> n.endsWith("_name_from_chunk"))
            .doesNotContain("trg_chunks_name_from_id", "trg_catalog_document_chunks_name_from_id", "trg_chunk_orphaned_at_name_from_id",
                "trg_topic_assignments_name_from_id");
    }

    @Test
    @Order(13)
    void theViewsKeepSecurityInvokerAndTheLabelByIdAndAppendTheId_aSharedLabelInTwoTenantsMultipliesNothing() throws Exception {
        requireDropped();
        for (String v : List.of("live_chunks", "collection_vector_stats")) {
            assertThat(PgCatalogProbes.relOptions(ctx, "nexus", v)).as("%s keeps security_invoker (a replace without it resets the option)", v)
                .contains("security_invoker=true");
        }
        assertThat(PgCatalogProbes.columnNames(ctx, "nexus", "live_chunks")).as("the label stays, the id is appended last")
            .containsExactly("tenant_id", "collection", "chash", "chunk_text", "embedding", "chunk_tsv", "metadata", "created_at", "dim", "collection_id");
        assertThat(PgCatalogProbes.columnNames(ctx, "nexus", "collection_vector_stats"))
            .containsExactly("tenant_id", "collection", "dim", "chunk_count", "last_write", "stored_count", "collection_id");
        // the same label in two tenants (the registry's key is (tenant_id, name) until step 5)
        String shared = docs("shared-lbl");
        for (String tenant : List.of(T, T2)) {
            PgContainerHelper.insertCollection(ctx, tenant, shared);
            chunk(tenant, shared, "v", 1, false);
            document(tenant, "lbl.1", shared);
            manifest(tenant, "lbl.1", 0, Chash.ofText(shared + "/v").toBytes(), shared, false);
        }
        for (String tenant : List.of(T, T2)) {
            var live = ctx.select(DSL.field(DSL.name("collection"), String.class), DSL.field(DSL.name("collection_id"), Long.class))
                .from(DSL.table(DSL.name("nexus", "live_chunks"))).where(DSL.field(DSL.name("tenant_id"), String.class).eq(tenant)).and(DSL.field(DSL.name("collection"), String.class).eq(shared)).fetch();
            assertThat(live).as("one live chunk row in %s, not one per tenant that shares the label", tenant).hasSize(1);
            assertThat(live.get(0).value1()).isEqualTo(shared);
            assertThat(live.get(0).value2()).as("by the tenant's own registry id").isEqualTo(id(tenant, shared));
            var stats = ctx.select(DSL.field(DSL.name("collection"), String.class), DSL.field(DSL.name("chunk_count"), Long.class),
                    DSL.field(DSL.name("stored_count"), Long.class), DSL.field(DSL.name("collection_id"), Long.class))
                .from(DSL.table(DSL.name("nexus", "collection_vector_stats")))
                .where(DSL.field(DSL.name("tenant_id"), String.class).eq(tenant)).and(DSL.field(DSL.name("collection"), String.class).eq(shared)).fetch();
            assertThat(stats).hasSize(1);
            assertThat(stats.get(0).value2()).isEqualTo(1L);
            assertThat(stats.get(0).value3()).isEqualTo(1L);
            assertThat(stats.get(0).value4()).isEqualTo(id(tenant, shared));
        }
    }

    // ── 3. the legs on the real on_complete ──────────────────────────────────────────────────────────────────────────────────

    @Test
    @Order(14)
    void theManifestStatementTriggersStampAndClearOrphanedAtById() throws Exception {
        requireDropped();
        String c = docs("trg");
        PgContainerHelper.insertCollection(ctx, T, c);
        byte[] a = chunk(T, c, "a", 1, false);
        byte[] b = chunk(T, c, "b", 1, false);
        byte[] x = chunk(T, c, "x", 1, false);
        document(T, "trg.1", c);
        long cid = id(T, c);

        // clear_orphaned_on_manifest_insert: a manifest row for a chunk that has an orphaned_at row clears it
        orphaned(T, cid, a, OffsetDateTime.now().minusDays(2));
        manifest(T, "trg.1", 0, a, c, false);
        assertThat(orphanedRows(T, cid, a)).as("insert: the manifest row cleared a's orphaned_at row").isZero();

        // stamp_chunks_on_manifest_delete: deleting the only manifest row of a chunk stamps it
        ctx.deleteFrom(CATALOG_DOCUMENT_CHUNKS).where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(T)).and(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq("trg.1")).execute();
        assertThat(orphanedRows(T, cid, a)).as("delete: a is stamped orphaned by its id").isEqualTo(1);
        var stamped = ctx.select(CHUNK_ORPHANED_AT.COLLECTION_ID, CHUNK_ORPHANED_AT.EMBEDDING_MODEL, CHUNK_ORPHANED_AT.ORPHANED_AT).from(CHUNK_ORPHANED_AT)
            .where(CHUNK_ORPHANED_AT.TENANT_ID.eq(T)).and(CHUNK_ORPHANED_AT.CHASH.eq(a)).fetchOne();
        assertThat(stamped.value1()).isEqualTo(cid);
        assertThat(stamped.value2()).isEqualTo(M768);

        // the conflict arm: a second delete of a chunk that already has an orphaned_at row refreshes it
        manifest(T, "trg.1", 0, a, c, false);
        assertThat(orphanedRows(T, cid, a)).isZero();
        orphaned(T, cid, a, OffsetDateTime.now().minusDays(3));
        ctx.deleteFrom(CATALOG_DOCUMENT_CHUNKS).where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(T)).and(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq("trg.1")).execute();
        assertThat(ctx.select(CHUNK_ORPHANED_AT.ORPHANED_AT).from(CHUNK_ORPHANED_AT).where(CHUNK_ORPHANED_AT.TENANT_ID.eq(T))
            .and(CHUNK_ORPHANED_AT.CHASH.eq(a)).fetchOne(0, OffsetDateTime.class)).as("delete over an existing stamp: refreshed, not duplicated")
            .isAfter(OffsetDateTime.now().minusDays(1));

        // stamp_chunks_on_manifest_update: repointing a manifest row from b to x stamps b and clears x
        manifest(T, "trg.1", 0, b, c, false);
        orphaned(T, cid, x, OffsetDateTime.now().minusDays(2));
        ctx.update(CATALOG_DOCUMENT_CHUNKS).set(CATALOG_DOCUMENT_CHUNKS.CHASH, x)
            .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(T)).and(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq("trg.1")).and(CATALOG_DOCUMENT_CHUNKS.POSITION.eq(0)).execute();
        assertThat(orphanedRows(T, cid, b)).as("update: the chunk the row left is stamped").isEqualTo(1);
        assertThat(orphanedRows(T, cid, x)).as("update: the chunk the row now names is cleared").isZero();
    }

    @Test
    @Order(15)
    void theFiveVectors085BodiesRunOnTheRealOnCompleteWithTheSameLabelInTwoTenants() throws Exception {
        requireDropped();
        int moved = 0;
        for (String tenant : List.of(T, T2)) {   // the same label in both tenants: no mover crosses over
            String origin = docs("mv");   // the same label in both tenants
            String sibling = "quarantine-" + origin;
            PgContainerHelper.insertCollection(ctx, tenant, origin);
            PgContainerHelper.insertCollection(ctx, tenant, sibling);
            byte[] h = chunk(tenant, origin, "orphan", 90, false);
            chunk(tenant, sibling, h, "stale copy", "{\"origin_collection\": \"" + origin + "\"}", 90);   // the chunk arm's ON CONFLICT DO UPDATE
            ctx.selectFrom(GC_QUARANTINE_ORPHANS.call(768, tenant, origin, sibling, TS, 20)).fetch();
            assertMoved(tenant, origin, sibling, h, "gc_quarantine_orphans");
            moved++;
        }
        assertThat(moved).as("non-vacuity").isEqualTo(2);
        assertThat(ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(T2), CHUNKS.COLLECTION_ID.eq(id(T2, docs("mv")))))
            .as("the other tenant's origin was not touched by the first tenant's move").isZero();

        move("gc_quarantine_orphans_bounded", "mvb", (o, q) -> ctx.selectFrom(GC_QUARANTINE_ORPHANS_BOUNDED.call(768, T, o, q, TS, 20, 100)).fetch());
        move("reaper_quarantine_chunks", "mvr", (o, q) -> ctx.selectFrom(REAPER_QUARANTINE_CHUNKS.call(T, o, q, TS, 100, null, 1.0, 0, false)).fetch());
        move("gc_quarantine_orphans_floored", "mvf", (o, q) ->
            ctx.selectFrom(GC_QUARANTINE_ORPHANS_FLOORED.call(768, T, o, q, TS, 20, null, null, null, false, EXPIRES)).fetch());
        restore("gc_restore_rereferenced", "rs1", (q, o) -> Routines.gcRestoreRereferenced(ctx.configuration(), 768, T, q, o));
        restore("gc_restore_rereferenced_bounded", "rs2", (q, o) -> ctx.selectFrom(GC_RESTORE_REREFERENCED_BOUNDED.call(768, T, q, o, 100)).fetch());
    }

    @Test
    @Order(16)
    void theRegistryArmMintsAFirstSiblingAndLeavesALiveOneAlone() throws Exception {
        requireDropped();
        // no sibling yet: the body registers it (ON CONFLICT (tenant_id, name) WHERE superseded_by_id IS NULL DO NOTHING arm); a second call finds it
        String origin = docs("reg");
        String sibling = "quarantine-" + origin;
        PgContainerHelper.insertCollection(ctx, T, origin);
        byte[] h = chunk(T, origin, "o", 90, false);
        assertThat(ctx.fetchCount(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID.eq(T), CATALOG_COLLECTIONS.NAME.eq(sibling))).isZero();
        ctx.selectFrom(GC_QUARANTINE_ORPHANS.call(768, T, origin, sibling, TS, 20)).fetch();
        var row = ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID, CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, CATALOG_COLLECTIONS.SUPERSEDED_BY).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(T)).and(CATALOG_COLLECTIONS.NAME.eq(sibling)).fetchOne();
        assertThat(row).as("the sibling was registered by the body").isNotNull();
        assertThat(row.value2()).as("live: no successor").isNull();
        assertThat(row.value3()).as("the body names superseded_by nowhere: the column's DEFAULT stands while it exists").isEqualTo("");
        assertThat(ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(T), CHUNKS.COLLECTION_ID.eq(row.value1()), CHUNKS.CHASH.eq(h))).isEqualTo(1);
        // a second orphan into the now-live sibling: DO NOTHING on the registry arm, DO UPDATE or insert on the chunk arm
        byte[] h2 = chunk(T, origin, "o2", 90, false);
        ctx.selectFrom(GC_QUARANTINE_ORPHANS_BOUNDED.call(768, T, origin, sibling, TS, 20, 100)).fetch();
        assertThat(ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(T), CHUNKS.COLLECTION_ID.eq(row.value1()), CHUNKS.CHASH.eq(h2))).isEqualTo(1);
        assertThat(ctx.fetchCount(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID.eq(T), CATALOG_COLLECTIONS.NAME.eq(sibling))).as("still one row").isEqualTo(1);
    }

    @Test
    @Order(17)
    void theExpiriesTheFlooredRefusalAndTheQuarantineRestoreRunOnTheRealOnComplete() throws Exception {
        requireDropped();
        expiry("gc_expire_quarantine", "ex1", false, false, (q, o) -> ctx.selectFrom(GC_EXPIRE_QUARANTINE.call(768, T, q, o, "2099-01-01T00:00:00Z", 1.0, 0, true)).fetch());
        expiry("gc_expire_quarantine", "ex2", false, false, (q, o) ->
            ctx.selectFrom(GC_EXPIRE_QUARANTINE_BOUNDED.call(768, T, q, o, "2099-01-01T00:00:00Z", 1.0, 0, true, 100, false)).fetch(), "gc_expire_quarantine_bounded");
        expiry("reaper_expire_quarantine", "ex3", true, false, (q, o) -> ctx.selectFrom(REAPER_EXPIRE_QUARANTINE.call(T, q, o, "2099-01-01T00:00:00Z", 100)).fetch());
        expiry("reaper_expire_client_quarantine", "ex4", false, true, (q, o) ->
            ctx.selectFrom(REAPER_EXPIRE_CLIENT_QUARANTINE.call(T, q, o, "2099-01-01T00:00:00Z", 100)).fetch());

        String origin = docs("fl");
        PgContainerHelper.insertCollection(ctx, T, origin);
        chunk(T, origin, "o1", 90, false);
        chunk(T, origin, "o2", 90, false);
        var rows = ctx.selectFrom(GC_QUARANTINE_ORPHANS_FLOORED.call(768, T, origin, "quarantine-" + origin, TS, 20, null, 0.1, 0, false, null)).fetch();
        assertThat(rows.get(0).get("refused", Boolean.class)).as("the floor refused the move").isTrue();
        assertAudit(T, "gc_quarantine_orphans_refused", origin);

        // quarantine_restore_chunks with a reattach: the restored chunk, its reattached manifest row (by id) and the audit row
        String o = docs("qr");
        String q = "quarantine-" + o;
        PgContainerHelper.insertCollection(ctx, T, o);
        PgContainerHelper.insertCollection(ctx, T, q);
        byte[] held = chunk(T, q, Chash.ofText(q + "/held").toBytes(), "held",
            "{\"origin_collection\": \"" + o + "\", \"quarantined_at\": \"" + TS + "\", \"catalog_doc_id\": \"qr.1\", \"chunk_index\": 0}", 1);
        document(T, "qr.1", o);
        ctx.selectFrom(QUARANTINE_RESTORE_CHUNKS.call(T, o, q, new String[] {HexFormat.of().formatHex(held)}, "p41", null, false, true)).fetch();
        assertThat(ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(T), CHUNKS.COLLECTION_ID.eq(id(T, o)), CHUNKS.CHASH.eq(held))).as("restored into the origin").isEqualTo(1);
        assertThat(ctx.select(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID).from(CATALOG_DOCUMENT_CHUNKS).where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(T))
            .and(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq("qr.1")).fetch(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID)).as("the reattach wrote the manifest row by id")
            .containsExactly(id(T, o));
        assertAudit(T, "quarantine_restore", o);
    }

    @Test
    @Order(18)
    void purgeTrashAndTheManifestKeyDeferralWorkWithManifestRowsStillPresent() throws Exception {
        requireDropped();
        // CatalogRepository#deferManifestChunkFk (deleteCollectionTxn's first step) names fk_catalog_chunks_chunk: the rename is what keeps it working
        String c = docs("defer");
        PgContainerHelper.insertCollection(ctx, T, c);
        byte[] h = chunk(T, c, "d", 1, false);
        document(T, "defer.1", c);
        manifest(T, "defer.1", 0, h, c, false);
        assertThatThrownBy(() -> ctx.deleteFrom(CHUNKS).where(CHUNKS.TENANT_ID.eq(T)).and(CHUNKS.CHASH.eq(h)).execute())
            .as("IMMEDIATE: a chunk with a manifest row cannot be deleted (the partition clones carry generated names, so the message names the table)")
            .hasMessageContaining("is still referenced from table \"catalog_document_chunks\"");
        su.setAutoCommit(false);
        try {
            CatalogRepository.deferManifestChunkFk(ctx);
            assertThat(ctx.deleteFrom(CHUNKS).where(CHUNKS.TENANT_ID.eq(T)).and(CHUNKS.CHASH.eq(h)).execute()).isEqualTo(1);
            ctx.deleteFrom(CATALOG_DOCUMENT_CHUNKS).where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(T)).and(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq("defer.1")).execute();
            su.commit();
        } catch (Exception e) {
            su.rollback();
            throw e;
        } finally {
            su.setAutoCommit(true);
        }
        assertThat(ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(T), CHUNKS.CHASH.eq(h))).isZero();

        // purge_trash: a trashed document with a manifest row and a chunk goes, and the audit row is written
        String pt = docs("pt");
        PgContainerHelper.insertCollection(ctx, "p41-trash", pt);
        byte[] ph = chunk("p41-trash", pt, "p", 1, false);
        document("p41-trash", "pt.1", pt);
        manifest("p41-trash", "pt.1", 0, ph, pt, false);
        ctx.update(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.DELETED_AT, OffsetDateTime.now().minusDays(400))
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq("p41-trash")).execute();
        PgContainerHelper.setTenant(su, "nexus.tenant", "p41-trash", false);
        try {
            Routines.purgeTrash(ctx.configuration(), YearToSecond.valueOf(Duration.ofSeconds(1)));
        } finally {
            PgContainerHelper.setTenant(su, "nexus.tenant", null, false);
        }
        assertThat(ctx.fetchCount(CATALOG_DOCUMENTS, CATALOG_DOCUMENTS.TENANT_ID.eq("p41-trash"))).as("the trashed document was purged").isZero();
        assertThat(ctx.fetchCount(CATALOG_DOCUMENT_CHUNKS, CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq("p41-trash"))).isZero();
        assertThat(ctx.fetchCount(GC_AUDIT, GC_AUDIT.TENANT_ID.eq("p41-trash"), GC_AUDIT.OPERATION.eq("purge_trash"))).as("purge_trash wrote its audit row").isEqualTo(1);
    }

    @Test
    @Order(19)
    void noSurvivorBodyOfTheRealSchemaNamesAColumnTheStep2DroppedAndTheLateBodiesAreTheOnesTheMoveWrote() throws Exception {
        requireDropped();
        var survivors = P41DropMoveDefinitionTest.survivors();
        // the fixture's word match is only the candidate list (`collection` alone is gc_audit's history column and a label some bodies return);
        // the verdict is the body's STRUCTURE: each survivor's live definition, parsed as the definition test parses the resource, names no
        // chunk-family column through any alias it binds (derived from the body's own FROM and JOIN), no source_collection and no superseded_by
        var definitions = PgCatalogProbes.functionDefinitionsIn(ctx, "nexus");
        int examined = 0;
        int wordsExamined = 0;
        for (String name : survivors) {
            var defs = definitions.entrySet().stream().filter(k -> k.getKey().startsWith(name + "(")).toList();
            assertThat(defs).as("%s exists on the real schema", name).isNotEmpty();
            for (var d : defs) {
                var parsed = P41DropMoveDefinitionTest.parse(d.getValue().definition() + ";");
                assertThat(parsed).as("the live body of %s parses to its statement", d.getKey()).isNotEmpty();
                for (var stmt : parsed) {
                    wordsExamined += stmt.bodyWords().size();
                }
                assertThat(P41DropMoveDefinitionTest.bodyProblems(parsed)).as("the live body of %s", d.getKey()).isEmpty();
                examined++;
            }
        }
        assertThat(examined).as("non-vacuity: every survivor's definition was parsed").isGreaterThanOrEqualTo(survivors.size());
        // the check is on the words the parser read out of the bodies: a parse that found no body would pass the problem check on nothing
        assertThat(wordsExamined).as("non-vacuity: parsed body words examined (44 survivors, thousands of words)").isGreaterThan(1000);
    }

    /**
     * G7: a leaf created AFTER the move gets one unique key, not two. {@code partition_ensure_leaf} (vectors-073) builds {@code <leaf>_cid_uq}
     * only when the parent carries no UNIQUE constraint on the id key; chunks keeps {@code chunks_cid_uq} (Q1: no primary key), so PostgreSQL's own
     * clone is the only key. Read from the real schema: this was expected to be a strict failure naming A2, and is not (T1 p41-phase-c). A2's
     * case is the table whose key BECOMES a primary key ({@code taxonomy_centroids}, step 4: the function's check is for contype 'u'), which is not
     * this move's.
     */
    @Test
    @Order(20)
    void aLeafCreatedAfterTheMoveGetsOneIdUniqueKey() throws Exception {
        requireDropped();
        String t = "p41-leaf";
        PgContainerHelper.insertCollection(ctx, t, docs("leaf"));
        Table<?> leaf = leafOf(t);
        List<String> keys = PgCatalogProbes.indexDefs(ctx, "nexus", leaf.getName()).stream()
            .filter(d -> d.contains("UNIQUE") && d.contains("(tenant_id, collection_id, chash, embedding_model)")).toList();
        assertThat(keys).as("the one cloned parent key").hasSize(1);
        assertThat(keys.get(0)).as("not the leaf's own _cid_uq").doesNotContain(leaf.getName() + "_cid_uq");
    }

    /**
     * The registry delete on the store the move leaves. STRICT EXPECTED FAILURE: {@code CatalogRepository#deleteCollectionTxn} still reads
     * {@code chunks.collection} (its step 1), which the move dropped, so the delete fails with 42703. The Java half is P4.0 stage B (G0 of the
     * plan: every read of the 17 name columns id-only), which is not in this base; Phase C is not mergeable ahead of it. The test pins the failure
     * and goes red when stage B lands, the cue to replace it with the end-to-end assertions below it.
     */
    @Test
    @Order(21)
    void deleteCollectionOnTheStoreTheMoveLeavesFailsOnTheDroppedColumnUntilStageBLands_strictExpectedFailure() throws Exception {
        requireDropped();
        String t = "p41-del";
        String c = docs("del");
        PgContainerHelper.insertCollection(ctx, t, c);
        long cid = id(t, c);
        byte[] held = chunk(t, c, "held", 1, false);
        byte[] orphan = chunk(t, c, "orphan", 90, false);
        document(t, "del.1", c);
        manifest(t, "del.1", 0, held, c, false);
        orphaned(t, cid, orphan, OffsetDateTime.now().minusDays(1));
        assertThat(ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(t))).as("non-vacuity: the chunks are there").isEqualTo(2);

        var cfg = new com.zaxxer.hikari.HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(PgContainerHelper.SVC_USERNAME);
        cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        cfg.setMaximumPoolSize(2);
        cfg.setAutoCommit(true);
        try (var svc = new com.zaxxer.hikari.HikariDataSource(cfg)) {
            var repo = new CatalogRepository(new dev.nexus.service.db.TenantScope(svc));
            assertThatThrownBy(() -> repo.deleteCollection(t, c)).as("stage B (P4.0, .34) is not in this base: when it is, this delete works")
                .satisfies(e -> {
                    // 42703 undefined_column (the SQLState, not the message text), for the dropped chunks.collection
                    org.postgresql.util.PSQLException psql = null;
                    for (Throwable x = e; x != null && psql == null; x = x.getCause()) {
                        if (x instanceof org.postgresql.util.PSQLException p) psql = p;
                    }
                    assertThat((Object) psql).as("a database error is the cause").isNotNull();
                    assertThat(psql.getSQLState()).as("undefined_column").isEqualTo("42703");
                    assertThat(psql.getMessage()).as("the column the server names").contains("chunks.collection");
                });
        }
        assertThat(ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(t))).as("the refused delete rolled back: nothing was removed").isEqualTo(2);
        assertThat(ctx.fetchCount(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID.eq(t), CATALOG_COLLECTIONS.COLLECTION_ID.eq(cid))).isEqualTo(1);
    }

    /**
     * topic_assignments after the drop: the statement triggers that survive ({@code topics_doc_count_recount_ins} and {@code _del}, bodies
     * redefined by the move) recount {@code topics.doc_count} through an id-only insert and delete. The column {@code source_collection} is gone,
     * so a recount that still read it would fail the first statement.
     */
    @Test
    @Order(22)
    void topicAssignmentsRecountDocCountThroughTheSurvivingTriggersAfterTheDrop() throws Exception {
        requireDropped();
        String t = "p41-ta";
        String c = docs("ta");
        PgContainerHelper.insertCollection(ctx, t, c);
        long cid = id(t, c);
        byte[] a = chunk(t, c, "a", 1, false);
        byte[] b = chunk(t, c, "b", 1, false);
        assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "topic_assignments", "source_collection")).as("non-vacuity: the column is gone").isFalse();
        for (String trigger : List.of("trg_topic_assignments_doc_count_ins", "trg_topic_assignments_doc_count_del")) {
            assertThat(ctx.fetchExists(DSL.selectOne().from(DSL.table(DSL.name("pg_catalog", "pg_trigger")))
                .where(DSL.field(DSL.name("tgname"), String.class).eq(trigger)))).as("%s survives the move", trigger).isTrue();
        }
        long topic = ctx.insertInto(TOPICS).set(TOPICS.TENANT_ID, t).set(TOPICS.LABEL, "ta").set(TOPICS.COLLECTION, c)
            .set(TOPICS.COLLECTION_ID, cid).set(TOPICS.CREATED_AT, OffsetDateTime.now()).returning(TOPICS.ID).fetchOne().getId();
        assertThat(docCount(t, topic)).as("a new topic counts nothing").isZero();

        assign(t, topic, a, cid);
        assertThat(docCount(t, topic)).as("one assignment inserted").isEqualTo(1);
        assign(t, topic, b, cid);
        assertThat(docCount(t, topic)).as("a second one").isEqualTo(2);
        ctx.deleteFrom(TOPIC_ASSIGNMENTS).where(TOPIC_ASSIGNMENTS.TENANT_ID.eq(t)).and(TOPIC_ASSIGNMENTS.TOPIC_ID.eq(topic))
            .and(TOPIC_ASSIGNMENTS.DOC_ID.eq(a)).execute();
        assertThat(docCount(t, topic)).as("one deleted: recounted by the delete trigger").isEqualTo(1);
        ctx.deleteFrom(TOPIC_ASSIGNMENTS).where(TOPIC_ASSIGNMENTS.TENANT_ID.eq(t)).and(TOPIC_ASSIGNMENTS.TOPIC_ID.eq(topic)).execute();
        assertThat(docCount(t, topic)).as("all deleted").isZero();
    }

    private void assign(String tenant, long topic, byte[] doc, long cid) {
        ctx.insertInto(TOPIC_ASSIGNMENTS).set(TOPIC_ASSIGNMENTS.TENANT_ID, tenant).set(TOPIC_ASSIGNMENTS.DOC_ID, doc)
            .set(TOPIC_ASSIGNMENTS.TOPIC_ID, topic).set(TOPIC_ASSIGNMENTS.ASSIGNED_BY, "it").set(TOPIC_ASSIGNMENTS.SIMILARITY, 0.5)
            .set(TOPIC_ASSIGNMENTS.EMBEDDING_MODEL, M768).set(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION_ID, cid).execute();
    }

    private int docCount(String tenant, long topic) {
        return ctx.select(TOPICS.DOC_COUNT).from(TOPICS).where(TOPICS.TENANT_ID.eq(tenant)).and(TOPICS.ID.eq(topic)).fetchOne(TOPICS.DOC_COUNT);
    }

    // ── helpers ──────────────────────────────────────────────────────────────────────────────────────────────────────────────

    private void requireDropped() {
        assertThat(dropped).as("the real on_complete ran (theRealOnCompleteRunsAndLosesNoRow); these legs need its schema").isTrue();
    }

    private String lastMessage;

    private void refused(String expectedState) throws Exception {
        String state = refusal();
        assertThat(state).as("the sqlstate of the refusal (%s)", lastMessage).isEqualTo(expectedState);
    }

    /** Runs the real on_complete in a transaction that always ends in a rollback on failure; returns the failing statement's SQLSTATE. */
    private String refusal() throws Exception {
        su.setAutoCommit(false);
        try {
            P41RealDrop.apply(su);
            su.commit();
            throw new AssertionError("the on_complete was expected to be refused, and it ran to commit");
        } catch (SQLException e) {
            su.rollback();
            lastMessage = e.getMessage();
            return e.getSQLState();
        } finally {
            su.setAutoCommit(true);
        }
    }

    /** The schema, as far as the drop can change it: columns, indexes, constraints, function definitions, view definitions. */
    private Map<String, String> digest() {
        Map<String, String> out = new TreeMap<>();
        PgCatalogProbes.columnsIn(ctx, List.of("nexus")).forEach(c -> out.put("col " + c.table() + "." + c.column(), c.dataType() + c.isNullable()));
        PgCatalogProbes.indexesIn(ctx, List.of("nexus")).forEach(i -> out.put("idx " + i.indexname(), i.indexdef()));
        PgCatalogProbes.constraintDefinitionsIn(ctx, List.of("nexus")).forEach(c -> out.put("con " + c.table() + "." + c.conname(), c.definition()));
        PgCatalogProbes.functionDefinitionsIn(ctx, "nexus").forEach((k, v) -> out.put("fn " + k, v.definition()));
        for (String v : List.of("live_chunks", "collection_vector_stats")) {
            out.put("view " + v, PgCatalogProbes.viewDefinition(ctx, "nexus", v) + java.util.Arrays.toString(PgCatalogProbes.relOptions(ctx, "nexus", v)));
        }
        return out;
    }

    private Map<String, Integer> rowCounts() {
        Map<String, Integer> out = new TreeMap<>();
        for (String t : List.of("chunks", "catalog_document_chunks", "chunk_orphaned_at", "topic_assignments", "topics", "catalog_documents", "catalog_collections")) {
            out.put(t, ctx.fetchCount(DSL.table(DSL.name("nexus", t))));
        }
        return out;
    }

    /** The tenant's tenant leaf of nexus.chunks (a partition of a model partition, bound FOR VALUES IN ('tenant')). */
    private Table<?> leafOf(String tenant) {
        var c = DSL.table(DSL.name("pg_catalog", "pg_class")).as("c");
        var n = DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n");
        List<String> leaf = ctx.select(DSL.field(DSL.name("c", "relname"), String.class)).from(c)
            .join(n).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("c", "relnamespace"))))
            .where(DSL.field(DSL.name("n", "nspname"), String.class).eq("nexus"))
            .and(DSL.field(DSL.name("c", "relname"), String.class).like("chunks%"))
            .and(DSL.field(DSL.name("c", "relispartition"), Boolean.class))
            .and(DSL.field(DSL.name("c", "relkind"), String.class).eq("r"))
            .and(DSL.function("pg_get_expr", String.class, DSL.field(DSL.name("c", "relpartbound")), DSL.field(DSL.name("c", "oid")))
                .eq("FOR VALUES IN ('" + tenant + "')"))
            .and(DSL.field(DSL.name("c", "oid")).in(DSL.select(DSL.field(DSL.name("i", "inhrelid"))).from(DSL.table(DSL.name("pg_catalog", "pg_inherits")).as("i"))
                .join(DSL.table(DSL.name("pg_catalog", "pg_class")).as("p")).on(DSL.field(DSL.name("p", "oid")).eq(DSL.field(DSL.name("i", "inhparent"))))
                .where(DSL.function("pg_get_expr", String.class, DSL.field(DSL.name("p", "relpartbound")), DSL.field(DSL.name("p", "oid")))
                    .eq("FOR VALUES IN ('" + M768 + "')"))))
            .fetch(0, String.class);
        assertThat(leaf).as("the one tenant leaf of nexus.chunks for %s under the model %s", tenant, M768).hasSize(1);
        return DSL.table(DSL.name("nexus", leaf.get(0)));
    }

    static String docs(String tag) {
        return "docs__p41-" + tag + "__" + M768 + "__v1";
    }

    private long id(String tenant, String name) {
        return CollectionIds.require(ctx, tenant, name);
    }

    private byte[] chunk(String tenant, String coll, String tag, int ageDays, boolean named) {
        return chunk(tenant, coll, Chash.ofText(coll + "/" + tag).toBytes(), tag + " text", "{}", ageDays, named);
    }

    private byte[] chunk(String tenant, String coll, byte[] hash, String text, String metadata, int ageDays) {
        return chunk(tenant, coll, hash, text, metadata, ageDays, false);
    }

    private byte[] chunk(String tenant, String coll, byte[] hash, String text, String metadata, int ageDays, boolean named) {
        var insert = ctx.insertInto(CHUNKS).set(CHUNKS.TENANT_ID, tenant).set(CHUNKS.CHASH, hash).set(CHUNKS.COLLECTION_ID, id(tenant, coll))
            .set(CHUNKS.EMBEDDING_MODEL, PgContainerHelper.collectionModel(ctx, tenant, coll)).set(CHUNKS.CHUNK_TEXT, text)
            .set(VectorSeeds.chunkEmbedding(768), VectorSeeds.vec(768, 0.1f)).set(CHUNKS.METADATA, JSONB.valueOf(metadata))
            .set(CHUNKS.LAST_WRITTEN_AT, OffsetDateTime.now().minusDays(ageDays));
        if (named) {
            insert = insert.set(CHUNKS.COLLECTION, coll);
        }
        insert.execute();
        return hash;
    }

    private void document(String tenant, String tumbler, String coll) {
        ctx.insertInto(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.TENANT_ID, tenant).set(CATALOG_DOCUMENTS.TUMBLER, tumbler)
            .set(CATALOG_DOCUMENTS.TITLE, "Doc " + tumbler).set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION, coll)
            .set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, id(tenant, coll)).execute();
    }

    private void manifest(String tenant, String doc, int position, byte[] chash, String coll, boolean named) {
        var insert = ctx.insertInto(CATALOG_DOCUMENT_CHUNKS).set(CATALOG_DOCUMENT_CHUNKS.TENANT_ID, tenant).set(CATALOG_DOCUMENT_CHUNKS.DOC_ID, doc)
            .set(CATALOG_DOCUMENT_CHUNKS.POSITION, position).set(CATALOG_DOCUMENT_CHUNKS.CHASH, chash)
            .set(CATALOG_DOCUMENT_CHUNKS.EMBEDDING_MODEL, PgContainerHelper.collectionModel(ctx, tenant, coll))
            .set(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID, id(tenant, coll));
        if (named) {
            insert = insert.set(CATALOG_DOCUMENT_CHUNKS.COLLECTION, coll);
        }
        insert.execute();
    }

    private void orphaned(String tenant, long cid, byte[] chash, OffsetDateTime at) {
        ctx.insertInto(CHUNK_ORPHANED_AT).set(CHUNK_ORPHANED_AT.TENANT_ID, tenant).set(CHUNK_ORPHANED_AT.COLLECTION_ID, cid)
            .set(CHUNK_ORPHANED_AT.CHASH, chash).set(CHUNK_ORPHANED_AT.ORPHANED_AT, at).set(CHUNK_ORPHANED_AT.EMBEDDING_MODEL, M768)
            .onConflict(CHUNK_ORPHANED_AT.TENANT_ID, CHUNK_ORPHANED_AT.COLLECTION_ID, CHUNK_ORPHANED_AT.CHASH)
            .doUpdate().set(CHUNK_ORPHANED_AT.ORPHANED_AT, at).execute();
    }

    private int orphanedRows(String tenant, long cid, byte[] chash) {
        return ctx.fetchCount(CHUNK_ORPHANED_AT, CHUNK_ORPHANED_AT.TENANT_ID.eq(tenant), CHUNK_ORPHANED_AT.COLLECTION_ID.eq(cid), CHUNK_ORPHANED_AT.CHASH.eq(chash));
    }

    private void assertMoved(String tenant, String origin, String sibling, byte[] h, String auditOp) {
        long sid = id(tenant, sibling);
        assertThat(ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(tenant), CHUNKS.COLLECTION_ID.eq(sid), CHUNKS.CHASH.eq(h)))
            .as("%s: the chunk is in the sibling by its id", auditOp).isEqualTo(1);
        assertThat(ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(tenant), CHUNKS.COLLECTION_ID.eq(id(tenant, origin)), CHUNKS.CHASH.eq(h)))
            .as("%s: and gone from the origin", auditOp).isZero();
        assertThat(ctx.select(DSL.jsonbGetAttributeAsText(CHUNKS.METADATA, "origin_collection_id")).from(CHUNKS)
            .where(CHUNKS.TENANT_ID.eq(tenant)).and(CHUNKS.COLLECTION_ID.eq(sid)).and(CHUNKS.CHASH.eq(h)).fetchOne(0, String.class))
            .as("%s: the quarantine tag carries the origin's id", auditOp).isEqualTo(Long.toString(id(tenant, origin)));
        assertThat(ctx.select(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID).from(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant))
            .and(CATALOG_COLLECTIONS.NAME.eq(sibling)).fetchOne(0, Long.class)).as("%s: the sibling is live", auditOp).isNull();
        assertAudit(tenant, auditOp, origin);
    }

    private void assertAudit(String tenant, String operation, String coll) {
        var ids = ctx.select(GC_AUDIT.COLLECTION_ID).from(GC_AUDIT).where(GC_AUDIT.TENANT_ID.eq(tenant)).and(GC_AUDIT.OPERATION.eq(operation))
            .and(GC_AUDIT.COLLECTION.eq(coll)).fetch(GC_AUDIT.COLLECTION_ID);
        assertThat(ids).as("gc_audit %s rows for %s", operation, coll).hasSize(1);
        assertThat(ids.get(0)).as("gc_audit %s collection_id", operation).isEqualTo(id(tenant, coll));
    }

    private interface MoveCall {
        void run(String origin, String quarantine) throws Exception;
    }

    private void move(String auditOp, String tag, MoveCall call) throws Exception {
        String origin = docs(tag);
        String sibling = "quarantine-" + origin;
        PgContainerHelper.insertCollection(ctx, T, origin);
        PgContainerHelper.insertCollection(ctx, T, sibling);
        byte[] h = chunk(T, origin, "orphan", 90, false);
        chunk(T, sibling, h, "stale copy", "{\"origin_collection\": \"" + origin + "\"}", 90);
        call.run(origin, sibling);
        assertMoved(T, origin, sibling, h, auditOp.equals("gc_quarantine_orphans_floored") ? "gc_quarantine_orphans" : auditOp.equals("reaper_quarantine_chunks") ? "reaper_quarantine" : auditOp);
    }

    private void restore(String auditOp, String tag, MoveCall call) throws Exception {
        String origin = docs(tag);
        String sibling = "quarantine-" + origin;
        PgContainerHelper.insertCollection(ctx, T, origin);
        PgContainerHelper.insertCollection(ctx, T, sibling);
        byte[] h = chunk(T, sibling, Chash.ofText(sibling + "/held").toBytes(), "held",
            "{\"origin_collection\": \"" + origin + "\", \"quarantined_at\": \"" + TS + "\"}", 1);
        document(T, tag + ".1", origin);
        // the manifest row names the origin's chunk, which is still in the sibling: the key is deferred for the move (DEFERRABLE INITIALLY IMMEDIATE)
        su.setAutoCommit(false);
        try {
            CatalogRepository.deferManifestChunkFk(ctx);
            manifest(T, tag + ".1", 0, h, origin, false);
            call.run(sibling, origin);
            su.commit();
        } catch (Exception e) {
            su.rollback();
            throw e;
        } finally {
            su.setAutoCommit(true);
        }
        assertThat(ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(T), CHUNKS.COLLECTION_ID.eq(id(T, origin)), CHUNKS.CHASH.eq(h)))
            .as("%s: restored into the origin by its id", auditOp).isEqualTo(1);
        assertAudit(T, auditOp, sibling);
    }

    private interface ExpiryCall {
        void run(String quarantine, String origin) throws Exception;
    }

    private void expiry(String auditOp, String tag, boolean engineOwned, boolean knowledge, ExpiryCall call) throws Exception {
        expiry(auditOp, tag, engineOwned, knowledge, call, auditOp);
    }

    private void expiry(String auditOp, String tag, boolean engineOwned, boolean knowledge, ExpiryCall call, String auditName) throws Exception {
        String origin = knowledge ? "knowledge__p41-" + tag + "__" + M768 + "__v1" : docs(tag);
        String sibling = "quarantine-" + origin;
        String meta = "{\"origin_collection\": \"" + origin + "\", \"quarantined_at\": \"2026-01-01T00:00:00Z\""
            + (engineOwned ? ", \"quarantined_by\": \"engine-reaper\", \"reaper_quarantined_at\": \"2026-01-01T00:00:00Z\"" : "") + "}";
        PgContainerHelper.insertCollection(ctx, T, origin);
        PgContainerHelper.insertCollection(ctx, T, sibling);
        chunk(T, sibling, Chash.ofText(sibling + "/old").toBytes(), "old", meta, 1);
        call.run(sibling, origin);
        assertAudit(T, auditName, sibling);
    }
}
