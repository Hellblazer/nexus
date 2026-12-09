// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.CANARY_QUERY_RING;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.CHASH_REMAP;
import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;
import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_ASPECTS;
import static dev.nexus.service.jooq.nexus.Tables.DOCUMENT_HIGHLIGHTS;
import static dev.nexus.service.jooq.nexus.Tables.PDF_PIPELINE;
import static dev.nexus.service.jooq.nexus.Tables.REEMBED_JOBS;
import static dev.nexus.service.jooq.nexus.Tables.TAXONOMY_CENTROIDS;
import static dev.nexus.service.jooq.nexus.Tables.TAXONOMY_META;
import static dev.nexus.service.jooq.nexus.Tables.TOPICS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.DmlUtilsTestFixtures;
import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import dev.nexus.service.db.DmlUtilsInstaller;
import dev.nexus.service.db.SchemaMigrator;
import dev.nexus.service.jooq.binding.Vector;
import org.jooq.Condition;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.SQLDialect;
import org.jooq.exception.DataAccessException;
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
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.function.Consumer;

/**
 * RDR-229 P4.1 step 4, Phase E (nexus-p2m1x.35): the eleven per-table CONTINUE changesets of
 * {@code vectors-094-rdr229-p41-step4-continue.xml}. The store is {@link Rdr229PostDropSchemaFixture}'s POST2 (the chunk family's names gone,
 * the other eleven tables' name columns and W-B triggers kept) with one row planted in each table; the drop move {@code rdr229-p41-drop} is
 * planted complete with typed jOOQ.
 *
 * <p>One planted failure at a time. A round plants one kind of failure on every table it applies to, runs the real migration, and asserts that
 * each of those tables' changesets is unrecorded and that its name columns, W-B trigger and function are all still there; the changesets the
 * round does not plant are recorded by hand first (a marker row each, removed after), so they cannot apply and take their columns before their
 * own rounds. The last test removes every plant and runs the migration once: all eleven apply, and each table is checked for its columns,
 * trigger, primary key, an INSERT that names no collection name, and the id-keyed ON CONFLICT writer upserting twice into one row (T8).
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class Rdr229P41Step4ChangesetsIntegrationTest {

    static final String FILE = "db/changelog/vectors-094-rdr229-p41-step4-continue.xml";
    static final String AUTHOR = "nexus-p2m1x.35";
    static final String DROP = "rdr229-p41-drop";
    static final String REEMBED_MOVE = "rdr229-reembed-source-model";
    static final String FORM_A = "vectors-078-13";
    static final String TENANT = "p41e";
    static final String MODEL = "minilm-l6-v2-384";
    static final String NAME_A = "docs__p41e-a__minilm-l6-v2-384__v1";
    static final String NAME_B = "docs__p41e-b__minilm-l6-v2-384__v1";

    /** One table of the step: its name columns, the NOT NULL id CHECK (null: none), the NAME_ID CHECKs its precondition also waits on (the nullable names, the target columns), the replacement indexes in precondition order, and its key afterwards. */
    record Tbl(String table, List<String> nameColumns, String check, List<String> nameIdChecks, List<String> indexes, String keyAfter) {
        String changeset() {
            return "rdr229-p41-step4-" + table;
        }

        String stamp() {
            return "rdr229-stamp-" + table;
        }

        String trigger() {
            return "trg_" + table + "_name_from_id";
        }

        String function() {
            return table + "_name_from_id";
        }
    }

    /** The ten tables of the changelog's CONTINUE arm; the eleventh, aspect_extraction_queue, is absent on this store (see {@link #theQueueChangesetIsRecordedWhereTheQueueIsAbsent}). */
    static final List<Tbl> TABLES = List.of(
        new Tbl("taxonomy_centroids", List.of("collection"), "taxonomy_centroids_collection_id_not_null", List.of(), List.of("taxonomy_centroids_cid_uq"),
            "taxonomy_centroids_pk PRIMARY KEY (tenant_id, collection_id, topic_id, embedding_model)"),
        new Tbl("document_aspects", List.of("collection"), "document_aspects_collection_id_not_null", List.of(), List.of("idx_doc_aspects_id_source_path_uq"), null),
        new Tbl("topics", List.of("collection"), "topics_collection_id_not_null", List.of(),
            List.of("idx_topics_root_label_id_uq", "idx_topics_tenant_collection_id"), null),
        new Tbl("taxonomy_meta", List.of("collection"), "taxonomy_meta_collection_id_not_null", List.of(), List.of("idx_taxonomy_meta_id_uq"),
            "idx_taxonomy_meta_id_uq PRIMARY KEY (tenant_id, collection_id)"),
        new Tbl("document_highlights", List.of("collection"), null, List.of("document_highlights_collection_id_check"),
            List.of("idx_doc_highlights_collection_id"), null),
        new Tbl("canary_query_ring", List.of("collection"), "canary_query_ring_collection_id_not_null", List.of(),
            List.of("idx_canary_query_ring_id_digest_uq"), "idx_canary_query_ring_id_digest_uq PRIMARY KEY (tenant_id, collection_id, vector_digest)"),
        new Tbl("catalog_documents", List.of("physical_collection"), null, List.of("catalog_documents_physical_collection_id_check"),
            List.of("idx_catalog_documents_collection_id_live", "idx_catalog_documents_collection_id_sensitive_live", "idx_catalog_documents_collection_id"),
            null),
        new Tbl("chash_remap", List.of("source_collection", "target_collection"), "chash_remap_source_collection_id_not_null", List.of("chash_remap_target_collection_id_check"),
            List.of("idx_chash_remap_id_old_id_uq"), "idx_chash_remap_id_old_id_uq PRIMARY KEY (tenant_id, source_collection_id, old_id)"),
        new Tbl("pdf_pipeline", List.of("collection"), "pdf_pipeline_collection_id_not_null", List.of(), List.of("idx_pdf_pipeline_id_uq"), null),
        new Tbl("reembed_jobs", List.of("source_collection", "target_collection"), "reembed_jobs_source_collection_id_not_null", List.of("reembed_jobs_target_collection_id_check"),
            List.of("idx_reembed_jobs_source_id_lock"), null));

    static final String QUEUE_CHANGESET = "rdr229-p41-step4-aspect_extraction_queue";

    PostgreSQLContainer<?> pg;
    Connection su;
    DSLContext ctx;
    Long idA;
    Long idB;
    final Map<String, OffsetDateTime> stampCompletedAt = new LinkedHashMap<>();
    OffsetDateTime dropCompletedAt;
    OffsetDateTime reembedCompletedAt;
    boolean queueRecordedAtFirstBoot;
    final Map<String, Map<String, Long>> pkBefore = new LinkedHashMap<>();
    final Map<String, String> pkDefBefore = new LinkedHashMap<>();

    @BeforeAll
    void bootAStoreAtPost2WithARowInEveryTable() throws Exception {
        pg = BootedSchema.startContainer();
        su = pg.createConnection("");
        Rdr229PostDropSchemaFixture.bootPreDropStore(su);
        P41RealDrop.apply(su);   // the drop move's real on_complete (it redefines the functions into their id-only bodies) before the shape goes on top, as ImportTestEnv.startPostDrop; the move row is planted below
        Rdr229PostDropSchemaFixture.applyShapeOnly(Shape.POST2, su);
        ctx = DSL.using(su, SQLDialect.POSTGRES);
        PgContainerHelper.ensureTenantPartitions(ctx, TENANT);
        PgContainerHelper.insertCollection(ctx, TENANT, NAME_A, MODEL);
        PgContainerHelper.insertCollection(ctx, TENANT, NAME_B, MODEL);
        idA = registryId(NAME_A);
        idB = registryId(NAME_B);
        PgContainerHelper.insertCatalogDocument(ctx, TENANT, "1.1.1");
        PgContainerHelper.insertCatalogDocument(ctx, TENANT, "1.1.2");   // document_highlights' doc_id is a foreign key to the document
        for (Writer w : writers()) {
            w.write(ctx, 0);   // the pre-drop row: the W-B trigger fills the name from the id
        }
        for (Tbl t : TABLES) {
            stampCompletedAt.put(t.table(), ctx.select(DATA_MOVES.COMPLETED_AT).from(DATA_MOVES).where(DATA_MOVES.LABEL.eq(t.stamp()))
                .fetchOne(DATA_MOVES.COMPLETED_AT));
            assertThat(stampCompletedAt.get(t.table())).as("non-vacuity: the booted store has completed %s", t.stamp()).isNotNull();
        }
        reembedCompletedAt = ctx.select(DATA_MOVES.COMPLETED_AT).from(DATA_MOVES).where(DATA_MOVES.LABEL.eq(REEMBED_MOVE)).fetchOne(DATA_MOVES.COMPLETED_AT);
        assertThat(reembedCompletedAt).as("non-vacuity: the booted store has completed %s", REEMBED_MOVE).isNotNull();
        for (Tbl t : TABLES) {
            pkDefBefore.put(t.table(), primaryKeyDefinition(t.table()));
        }
        plantTheCompletedDropMove();
        assertThat(recorded()).as("the boots before the drop move completed recorded none of the ten").isEmpty();
        queueRecordedAtFirstBoot = allRecorded().contains(QUEUE_CHANGESET);   // asserted by theQueueChangesetIsRecordedWhereTheQueueIsAbsent
    }

    @AfterAll
    void stop() throws Exception {
        if (su != null) su.close();
        if (pg != null) pg.stop();
    }

    // -- the rounds -------------------------------------------------------------------------------------------------

    @Test
    @Order(1)
    void aStampMoveThatIsNotCompleteSkipsOnlyItsOwnTableAndLeavesNoRecord() throws Exception {
        Set<String> all = allTables();
        round("stamp", all, () -> {
            for (Tbl t : TABLES) {
                ctx.update(DATA_MOVES).setNull(DATA_MOVES.COMPLETED_AT).where(DATA_MOVES.LABEL.eq(t.stamp())).execute();
            }
        }, () -> {
            for (Tbl t : TABLES) {
                ctx.update(DATA_MOVES).set(DATA_MOVES.COMPLETED_AT, stampCompletedAt.get(t.table())).where(DATA_MOVES.LABEL.eq(t.stamp())).execute();
            }
        });
        // one table at a time: a stamp reopened for one table does not hold back another's changeset
        Tbl only = TABLES.get(3);
        round("stamp of " + only.table() + " only", Set.of(only.table()),
            () -> ctx.update(DATA_MOVES).setNull(DATA_MOVES.COMPLETED_AT).where(DATA_MOVES.LABEL.eq(only.stamp())).execute(),
            () -> ctx.update(DATA_MOVES).set(DATA_MOVES.COMPLETED_AT, stampCompletedAt.get(only.table())).where(DATA_MOVES.LABEL.eq(only.stamp())).execute());
    }

    @Test
    @Order(2)
    void theDropMoveNotCompleteSkipsEveryTable() throws Exception {
        round("drop", allTables(), () -> ctx.update(DATA_MOVES).setNull(DATA_MOVES.COMPLETED_AT).where(DATA_MOVES.LABEL.eq(DROP)).execute(),
            () -> ctx.update(DATA_MOVES).set(DATA_MOVES.COMPLETED_AT, dropCompletedAt).where(DATA_MOVES.LABEL.eq(DROP)).execute());
    }

    @Test
    @Order(3)
    void aReplacementIndexThatIsNotValidSkipsItsTableOneIndexAtATime() throws Exception {
        int deepest = TABLES.stream().mapToInt(t -> t.indexes().size()).max().orElseThrow();
        assertThat(deepest).as("catalog_documents has three replacement indexes").isEqualTo(3);
        for (int i = 0; i < deepest; i++) {
            final int k = i;
            Set<String> planted = new LinkedHashSet<>();
            for (Tbl t : TABLES) {
                if (t.indexes().size() > k) planted.add(t.table());
            }
            round("index #" + k, planted, () -> {
                for (Tbl t : TABLES) {
                    if (t.indexes().size() > k) setIndexValid(t.indexes().get(k), false);
                }
            }, () -> {
                for (Tbl t : TABLES) {
                    if (t.indexes().size() > k) setIndexValid(t.indexes().get(k), true);
                }
            });
        }
    }

    @Test
    @Order(4)
    void anIdCheckThatIsNotValidatedSkipsItsTable() throws Exception {
        Set<String> planted = new LinkedHashSet<>();
        for (Tbl t : TABLES) {
            if (t.check() != null) planted.add(t.table());
        }
        assertThat(planted).as("document_highlights and catalog_documents have no id CHECK").hasSize(8)
            .doesNotContain("document_highlights", "catalog_documents");
        round("check", planted, () -> {
            for (Tbl t : TABLES) {
                if (t.check() != null) setCheckValidated(t.table(), t.check(), false);
            }
        }, () -> {
            for (Tbl t : TABLES) {
                if (t.check() != null) setCheckValidated(t.table(), t.check(), true);
            }
        });
    }

    /**
     * The NAME_ID CHECKs (the name is empty exactly where the id is NULL) of the two nullable-name tables and of the target column of the two tables
     * whose NOT NULL check is on the source: nothing else proves, before the name goes, that every name had its id.
     */
    @Test
    @Order(5)
    void aNameIdCheckThatIsNotValidatedSkipsItsTable() throws Exception {
        Map<String, List<String>> planted = new LinkedHashMap<>();
        for (Tbl t : TABLES) {
            if (!t.nameIdChecks().isEmpty()) planted.put(t.table(), t.nameIdChecks());
        }
        assertThat(planted.keySet()).as("four tables carry a NAME_ID arm").containsExactly("document_highlights", "catalog_documents", "chash_remap", "reembed_jobs");
        for (var e : planted.entrySet()) {
            for (String check : e.getValue()) {
                assertThat(checkValidated(e.getKey(), check)).as("non-vacuity: %s of %s is validated on the booted store", check, e.getKey()).isTrue();
            }
        }
        round("name id check", planted.keySet(), () -> planted.forEach((table, checks) -> checks.forEach(c -> setCheckValidated(table, c, false))),
            () -> planted.forEach((table, checks) -> checks.forEach(c -> setCheckValidated(table, c, true))));
        for (var e : planted.entrySet()) {   // and one table at a time: a table's own arm, not another's, holds it back
            round("name id check of " + e.getKey() + " only", Set.of(e.getKey()), () -> e.getValue().forEach(c -> setCheckValidated(e.getKey(), c, false)),
                () -> e.getValue().forEach(c -> setCheckValidated(e.getKey(), c, true)));
        }
    }

    /**
     * RESTRICT refuses a view that still names the column: the changeset is skipped, nothing is recorded, and the trigger, the function and the
     * column are all still there (the statements ran in one transaction that rolled back).
     */
    @Test
    @Order(6)
    void aViewThatStillNamesTheColumnRefusesTheDropAtomically() throws Exception {
        var view = DSL.name("nexus", "p41e_refusal_view");
        round("view over catalog_documents.physical_collection", Set.of("catalog_documents"),
            () -> ctx.createView(view).as(DSL.select(DSL.field(DSL.name("physical_collection"))).from(tableOf("catalog_documents"))).execute(),
            () -> ctx.dropView(view).execute());
        assertThat(PgCatalogProbes.tableExists(ctx, "nexus", "p41e_refusal_view")).as("the view is gone again").isFalse();
    }

    @Test
    @Order(7)
    void catalogDocumentsWaitsForTheFormAChangesetThatRewritesCollectionDocCounts() throws Exception {
        var changelog = DSL.table(DSL.name("public", "databasechangelog"));
        var id = DSL.field(DSL.name("id"), String.class);
        var saved = ctx.selectFrom(changelog).where(id.eq(FORM_A)).fetch();
        assertThat(saved).as("non-vacuity: %s is recorded on the booted store", FORM_A).hasSize(1);
        round("form A", Set.of("catalog_documents"), () -> ctx.deleteFrom(changelog).where(id.eq(FORM_A)).execute(), () -> {
            ctx.deleteFrom(changelog).where(id.eq(FORM_A)).execute();
            ctx.insertInto(changelog).set(saved.get(0).intoMap()).execute();
        });
        assertThat(ctx.fetchCount(changelog, id.eq(FORM_A))).as("%s is back", FORM_A).isEqualTo(1);
    }

    @Test
    @Order(8)
    void reembedJobsWaitsForTheSourceModelMove() throws Exception {
        round("reembed move", Set.of("reembed_jobs"), () -> ctx.update(DATA_MOVES).setNull(DATA_MOVES.COMPLETED_AT).where(DATA_MOVES.LABEL.eq(REEMBED_MOVE)).execute(),
            () -> ctx.update(DATA_MOVES).set(DATA_MOVES.COMPLETED_AT, reembedCompletedAt).where(DATA_MOVES.LABEL.eq(REEMBED_MOVE)).execute());
    }

    @Test
    @Order(9)
    void noRoundLeftAnythingPlantedOrMarked() {
        assertThat(allRecorded()).as("nothing of the file is recorded but the retired queue's changeset (recorded at the first boot): no marker stayed, no plant applied")
            .containsExactly(QUEUE_CHANGESET);
        for (Tbl t : TABLES) {
            for (String column : t.nameColumns()) {
                assertThat(PgCatalogProbes.columnExists(ctx, "nexus", t.table(), column)).as("%s.%s is still there before the application", t.table(), column).isTrue();
            }
            assertThat(triggerExists(t.trigger())).as("%s: its W-B trigger is still there", t.table()).isTrue();
            for (String check : t.nameIdChecks()) {
                assertThat(checkValidated(t.table(), check)).as("%s: %s is back to validated", t.table(), check).isTrue();
            }
        }
    }

    // -- the application ---------------------------------------------------------------------------------------------

    @Test
    @Order(10)
    void onceEveryPreconditionHoldsAllElevenApplyAtOneBootAndEachTableIsRight() throws Exception {
        migrate();

        Set<String> expected = new LinkedHashSet<>();
        for (Tbl t : TABLES) expected.add(t.changeset());
        expected.add(QUEUE_CHANGESET);
        assertThat(allRecorded()).as("the eleven changesets, each recorded once").containsExactlyInAnyOrderElementsOf(expected);
        assertThat(ctx.fetchCount(CHANGELOG, CL_FILE.eq(FILE))).as("no row twice").isEqualTo(11);

        for (Tbl t : TABLES) {
            for (String column : t.nameColumns()) {
                assertThat(PgCatalogProbes.columnExists(ctx, "nexus", t.table(), column)).as("%s.%s is gone", t.table(), column).isFalse();
            }
            assertThat(triggerExists(t.trigger())).as("%s: the W-B trigger is gone", t.table()).isFalse();
            assertThat(PgCatalogProbes.routineExists(ctx, "nexus", t.function())).as("%s: the W-B function is gone", t.table()).isFalse();
            if (t.keyAfter() != null) {
                assertThat(primaryKeyDefinition(t.table())).as("%s: the primary key", t.table()).isEqualTo(t.keyAfter());
            } else {
                assertThat(primaryKeyDefinition(t.table())).as("%s: its primary key is not the step's to change", t.table())
                    .isEqualTo(pkDefBefore.get(t.table()));
            }
            assertThat(ctx.fetchCount(tableOf(t.table()))).as("%s: the planted row stayed", t.table()).isGreaterThanOrEqualTo(1);
        }
        assertThat(PgCatalogProbes.constraintExists(ctx, "taxonomy_centroids_cid_uq")).as("the centroids UNIQUE went into the primary key").isFalse();
        for (Tbl t : TABLES) {
            for (String index : t.indexes()) {
                if (!index.equals("taxonomy_centroids_cid_uq")) {
                    assertThat(PgCatalogProbes.indexIsValid(ctx, index)).as("%s is still there and valid", index).isTrue();
                }
            }
        }
    }

    @Test
    @Order(11)
    void aWriterThatNamesOnlyTheIdInsertsAndTheIdKeyedUpsertLeavesOneRow() throws Exception {
        requireApplied();
        for (Writer w : writers()) {
            w.write(ctx, 1);                       // an INSERT after the changeset: a W-B trigger naming the dropped column would 42703 it
            long once = w.rows(ctx, 1);
            assertThat(once).as("%s: the INSERT wrote its row", w.table).isEqualTo(1);
            w.write(ctx, 1);                       // the same key again: the ON CONFLICT arbiter on the id key
            w.write(ctx, 0);                       // and the pre-drop row's key
            assertThat(w.rows(ctx, 1)).as("%s: the id-keyed ON CONFLICT upserts twice into one row", w.table).isEqualTo(1);
            assertThat(w.rows(ctx, 0)).as("%s: the pre-drop row's key stays one row", w.table).isEqualTo(1);
        }
    }

    @Test
    @Order(12)
    void reembedJobsLockStillRefusesASecondActiveJobOnTheSameSourceById() throws Exception {
        requireApplied();
        UUID second = UUID.nameUUIDFromBytes("p41e-second-job".getBytes());
        assertThatThrownBy(() -> ctx.insertInto(REEMBED_JOBS).set(REEMBED_JOBS.TENANT_ID, TENANT).set(REEMBED_JOBS.JOB_ID, second)
            .set(REEMBED_JOBS.STATE, "planned").set(REEMBED_JOBS.STARTED_AT, OffsetDateTime.now()).set(REEMBED_JOBS.UPDATED_AT, OffsetDateTime.now())
            .set(REEMBED_JOBS.SOURCE_COLLECTION_ID, idA).set(REEMBED_JOBS.TARGET_COLLECTION_ID, idB).execute())
            .isInstanceOfSatisfying(DataAccessException.class, e -> assertThat(e.sqlState()).as("unique_violation").isEqualTo("23505"));
    }

    @Test
    @Order(13)
    void aCentroidsLeafMadeAfterThePrimaryKeyGetsNoSecondIdUnique() throws Exception {
        requireApplied();
        var indexes = DSL.table(DSL.name("pg_catalog", "pg_indexes"));
        Field<String> name = DSL.field(DSL.name("indexname"), String.class);
        Field<String> table = DSL.field(DSL.name("tablename"), String.class);
        Field<String> schema = DSL.field(DSL.name("schemaname"), String.class);
        Condition centroidsLeafUnique = schema.eq("nexus").and(table.like("taxonomy\\_centroids%", '\\')).and(name.like("%\\_cid\\_uq", '\\'));
        Condition centroidsLeafPkey = schema.eq("nexus").and(table.like("taxonomy\\_centroids%", '\\')).and(name.like("%\\_pkey", '\\'));
        int before = ctx.fetchCount(indexes, centroidsLeafUnique);
        int pkeysBefore = ctx.fetchCount(indexes, centroidsLeafPkey);
        PgContainerHelper.ensureTenantPartitions(ctx, "p41e2");   // makes the centroids leaf of a new tenant under the promoted key
        assertThat(ctx.fetchCount(indexes, centroidsLeafPkey)).as("non-vacuity: the new leaf carries the primary key's own index, one more than before")
            .isGreaterThan(pkeysBefore);
        assertThat(ctx.fetchCount(indexes, centroidsLeafUnique)).as("no <leaf>_cid_uq is added to a leaf made under the primary key").isEqualTo(before);
        assertThat(PgCatalogProbes.constraintCountByType(ctx, "nexus", "taxonomy_centroids", "p")).as("one primary key on the parent").isEqualTo(1);
    }

    /**
     * The export's declared keys of the four tables whose key changes (taxonomy_meta, taxonomy_centroids, canary_query_ring, chash_remap) name the collection by
     * name. Against the store the changesets have shaped, {@code TenantExport.keyedFor} yields the key the table now has: the id in the name's place,
     * which is each table's new primary key, column for column.
     */
    @Test
    @Order(15)
    void theExportKeysOfTheFourKeyedTablesAreTheLivePrimaryKeysOnceTheNameIsGone() throws Exception {
        requireApplied();
        Map<String, String> declaredName = Map.of("taxonomy_meta", "collection", "taxonomy_centroids", "collection", "canary_query_ring", "collection",
            "chash_remap", "source_collection");
        for (String table : List.of("taxonomy_meta", "taxonomy_centroids", "canary_query_ring", "chash_remap")) {
            var declared = dev.nexus.service.db.TenantExport.entry(table).orElseThrow();
            assertThat(declared.primaryKey()).as("non-vacuity: %s declares a key naming the collection by name", table)
                .extracting(dev.nexus.service.db.TenantExport.Column::name).contains(declaredName.get(table));
            List<String> live = PgCatalogProbes.columnNames(ctx, "nexus", table);
            assertThat(live).as("non-vacuity: %s no longer has the name column the declared key names", table).doesNotContain(declaredName.get(table));
            List<String> keyed = dev.nexus.service.db.TenantExport.keyedFor(declared, live).primaryKey().stream()
                .map(dev.nexus.service.db.TenantExport.Column::name).toList();
            String def = primaryKeyDefinition(table);
            List<String> livePk = List.of(def.substring(def.indexOf('(') + 1, def.lastIndexOf(')')).split(",\\s*"));
            assertThat(keyed).as("%s: the export key is the live primary key", table).isEqualTo(livePk);
        }
    }

    // -- the queue ---------------------------------------------------------------------------------------------------

    /**
     * The retired queue is absent on this store. Its changeset passes at once where the table or its collection column is absent, and its
     * body then does nothing, so it is RECORDED (never skipped for ever, which would ask p41RestartNeeded() for a restart at every boot). It is
     * recorded at the first boot, before the drop move completes, and stays so.
     */
    @Test
    @Order(14)
    void theQueueChangesetIsRecordedWhereTheQueueIsAbsent() {
        assertThat(PgCatalogProbes.tableExists(ctx, "nexus", "aspect_extraction_queue")).as("non-vacuity: the queue is absent").isFalse();
        assertThat(queueRecordedAtFirstBoot).as("recorded at the first boot, with the drop move still open").isTrue();
        assertThat(allRecorded()).contains(QUEUE_CHANGESET);
        assertThat(exectype()).as("an absent table is a recorded no-op: exactly EXECUTED (Liquibase allows one preConditions a changeset, so the absent arm is in the check)")
            .isEqualTo("EXECUTED");
        // and it changes nothing: run it again (its row deleted, every other changeset of the file recorded) and the schema is the one it found
        Set<String> before = schemaSnapshot();
        assertThat(before).as("non-vacuity: the snapshot reads the shaped schema").isNotEmpty();
        ctx.deleteFrom(CHANGELOG).where(CL_FILE.eq(FILE)).and(CL_ID.eq(QUEUE_CHANGESET)).execute();
        assertThat(allRecorded()).as("premise: only the queue's row is gone").hasSize(10).doesNotContain(QUEUE_CHANGESET);
        try {
            migrate();
        } catch (Exception e) {
            throw new AssertionError("the re-run of the queue changeset failed", e);
        }
        assertThat(allRecorded()).as("the queue changeset is recorded again, and nothing else of the file ran").hasSize(11).contains(QUEUE_CHANGESET);
        assertThat(exectype()).isEqualTo("EXECUTED");
        assertThat(schemaSnapshot()).as("the queue changeset created and dropped nothing").isEqualTo(before);
    }

    String exectype() {
        return ctx.select(DSL.field(DSL.name("exectype"), String.class)).from(CHANGELOG).where(CL_ID.eq(QUEUE_CHANGESET)).and(CL_FILE.eq(FILE))
            .fetchOne(DSL.field(DSL.name("exectype"), String.class));
    }

    /** The nexus schema's columns, triggers, routines and constraints, as one set of strings. */
    Set<String> schemaSnapshot() {
        Set<String> out = new LinkedHashSet<>();
        var cols = DSL.table(DSL.name("information_schema", "columns"));
        Field<String> tn = DSL.field(DSL.name("table_name"), String.class);
        Field<String> cn = DSL.field(DSL.name("column_name"), String.class);
        ctx.select(tn, cn).from(cols).where(DSL.field(DSL.name("table_schema"), String.class).eq("nexus")).fetch().forEach(r -> out.add("col " + r.value1() + "." + r.value2()));
        ctx.select(DSL.field(DSL.name("tgname"), String.class)).from(DSL.table(DSL.name("pg_catalog", "pg_trigger")))
            .where(DSL.field(DSL.name("tgisinternal"), Boolean.class).isFalse()).fetch().forEach(r -> out.add("trigger " + r.value1()));
        ctx.select(DSL.field(DSL.name("routine_name"), String.class)).from(DSL.table(DSL.name("information_schema", "routines")))
            .where(DSL.field(DSL.name("routine_schema"), String.class).eq("nexus")).fetch().forEach(r -> out.add("routine " + r.value1()));
        PgCatalogProbes.constraintDefinitionsIn(ctx, List.of("nexus")).forEach(c -> out.add("constraint " + c.table() + " " + c.conname() + " " + c.definition()));
        return out;
    }

    /** The tests after the application run on the shaped store: refuse to run on one the changesets did not shape (they would pass on the old shape). */
    void requireApplied() {
        assertThat(allRecorded()).as("the eleven changesets applied (test order: the application test runs first)").hasSize(11);
        for (Tbl t : TABLES) {
            for (String column : t.nameColumns()) {
                assertThat(PgCatalogProbes.columnExists(ctx, "nexus", t.table(), column)).as("%s.%s is gone", t.table(), column).isFalse();
            }
        }
    }

    // -- machinery -----------------------------------------------------------------------------------------------------

    Set<String> allTables() {
        Set<String> all = new LinkedHashSet<>();
        for (Tbl t : TABLES) all.add(t.table());
        return all;
    }

    /**
     * Plants, runs the real migration, asserts each planted table is skipped (unrecorded, columns, trigger and function in place), restores.
     * Every table not planted is first recorded by a marker row, so that it cannot apply and spend its own failure rounds.
     */
    void round(String name, Set<String> planted, Runnable plant, Runnable restore) throws Exception {
        List<String> markerIds = new ArrayList<>();
        for (Tbl t : TABLES) {
            if (!planted.contains(t.table())) markerIds.add(t.changeset());
        }
        mark(markerIds);
        try {
            plant.run();
            migrate();
            Set<String> recordedNow = recorded();
            for (Tbl t : TABLES) {
                if (!planted.contains(t.table())) continue;
                assertThat(recordedNow).as("round %s: %s is skipped and unrecorded", name, t.changeset()).doesNotContain(t.changeset());
                for (String column : t.nameColumns()) {
                    assertThat(PgCatalogProbes.columnExists(ctx, "nexus", t.table(), column)).as("round %s: %s.%s stays", name, t.table(), column).isTrue();
                }
                assertThat(triggerExists(t.trigger())).as("round %s: %s keeps its W-B trigger", name, t.table()).isTrue();
                assertThat(PgCatalogProbes.routineExists(ctx, "nexus", t.function())).as("round %s: %s keeps its W-B function", name, t.table()).isTrue();
            }
        } finally {
            restore.run();
            unmark(markerIds);
        }
        // the restored store applies nothing it should not have: the only changesets recorded are none
        assertThat(recorded()).as("round %s left nothing recorded", name).isEmpty();
    }

    void migrate() throws Exception {
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(su.getMetaData().getURL());
        cfg.setUsername(DmlUtilsTestFixtures.ADMIN);
        cfg.setPassword(DmlUtilsTestFixtures.ADMIN_PASSWORD);
        cfg.setMaximumPoolSize(1);
        try (var admin = new HikariDataSource(cfg)) {
            SchemaMigrator.migrate(admin, new DmlUtilsInstaller(true));
        }
    }

    static final org.jooq.Table<?> CHANGELOG = DSL.table(DSL.name("public", "databasechangelog"));
    static final Field<String> CL_ID = DSL.field(DSL.name("id"), String.class);
    static final Field<String> CL_FILE = DSL.field(DSL.name("filename"), String.class);

    /** Every changeset of the file recorded in databasechangelog, hand-made markers included. */
    Set<String> allRecorded() {
        return new LinkedHashSet<>(ctx.select(CL_ID).from(CHANGELOG).where(CL_FILE.eq(FILE)).fetch(CL_ID));
    }

    /** The ten per-table changesets recorded, hand-made markers excluded (the retired queue's is recorded at the first boot: see {@link #theQueueChangesetIsRecordedWhereTheQueueIsAbsent}). */
    Set<String> recorded() {
        Set<String> out = allRecorded();
        out.removeAll(markers());
        out.remove(QUEUE_CHANGESET);
        return out;
    }

    private final Set<String> markerIdsNow = new LinkedHashSet<>();

    Set<String> markers() {
        return markerIdsNow;
    }

    void mark(List<String> ids) {
        int order = ctx.select(DSL.max(DSL.field(DSL.name("orderexecuted"), Integer.class))).from(CHANGELOG).fetchOne().value1();
        for (String id : ids) {
            order++;
            ctx.insertInto(CHANGELOG).set(CL_ID, id).set(DSL.field(DSL.name("author"), String.class), AUTHOR).set(CL_FILE, FILE)
                .set(DSL.field(DSL.name("dateexecuted"), OffsetDateTime.class), OffsetDateTime.now())
                .set(DSL.field(DSL.name("orderexecuted"), Integer.class), order)
                .set(DSL.field(DSL.name("exectype"), String.class), "EXECUTED").execute();
            markerIdsNow.add(id);
        }
    }

    void unmark(List<String> ids) {
        ctx.deleteFrom(CHANGELOG).where(CL_FILE.eq(FILE)).and(CL_ID.in(ids)).execute();
        markerIdsNow.removeAll(ids);
    }

    void plantTheCompletedDropMove() {
        dropCompletedAt = OffsetDateTime.now();
        ctx.insertInto(DATA_MOVES).set(DATA_MOVES.LABEL, DROP).set(DATA_MOVES.TEMPLATE, "the template text of a move")
            .set(DATA_MOVES.DRIVING_SCHEMA, "nexus").set(DATA_MOVES.DRIVING_TABLE, "chunks").set(DATA_MOVES.CHUNK_SIZE, 1000)
            .set(DATA_MOVES.SLEEP_MS, 50).set(DATA_MOVES.STATEMENT_TIMEOUT_MS, 1400)
            .set(DATA_MOVES.VERIFICATION, "the verification query of a move").set(DATA_MOVES.CHANGESET_ID, "engine:" + DROP + ":test")
            .set(DATA_MOVES.COMPLETED_AT, dropCompletedAt).execute();
    }

    void setIndexValid(String index, boolean valid) {
        if (valid) {
            PgContainerHelper.markIndexValid(su, "nexus", index);
        } else {
            PgContainerHelper.markIndexInvalid(su, "nexus", index);
        }
    }

    /** The CHECK's validity flag, as the P3.1 down-step leaves it (jOOQ cannot add a CHECK NOT VALID; the catalog row is what the precondition reads). */
    void setCheckValidated(String table, String check, boolean validated) {
        var cls = DSL.table(DSL.name("pg_catalog", "pg_class")).as("c");
        var nsp = DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n");
        int n = ctx.update(DSL.table(DSL.name("pg_catalog", "pg_constraint")))
            .set(DSL.field(DSL.name("convalidated"), Boolean.class), validated)
            .where(DSL.field(DSL.name("conname"), String.class).eq(check))
            .and(DSL.field(DSL.name("conrelid")).eq(DSL.select(DSL.field(DSL.name("c", "oid"))).from(cls).join(nsp)
                .on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("c", "relnamespace"))))
                .where(DSL.field(DSL.name("n", "nspname"), String.class).eq("nexus")).and(DSL.field(DSL.name("c", "relname"), String.class).eq(table))))
            .execute();
        assertThat(n).as("the CHECK %s of %s is there to plant", check, table).isEqualTo(1);
    }

    boolean checkValidated(String table, String check) {
        var cls = DSL.table(DSL.name("pg_catalog", "pg_class")).as("c");
        var nsp = DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n");
        return Boolean.TRUE.equals(ctx.select(DSL.field(DSL.name("convalidated"), Boolean.class)).from(DSL.table(DSL.name("pg_catalog", "pg_constraint")))
            .where(DSL.field(DSL.name("conname"), String.class).eq(check))
            .and(DSL.field(DSL.name("conrelid")).eq(DSL.select(DSL.field(DSL.name("c", "oid"))).from(cls).join(nsp)
                .on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("c", "relnamespace"))))
                .where(DSL.field(DSL.name("n", "nspname"), String.class).eq("nexus")).and(DSL.field(DSL.name("c", "relname"), String.class).eq(table))))
            .fetchOne(DSL.field(DSL.name("convalidated"), Boolean.class)));
    }

    boolean triggerExists(String trigger) {
        return ctx.fetchExists(DSL.table(DSL.name("pg_catalog", "pg_trigger")), DSL.field(DSL.name("tgname"), String.class).eq(trigger));
    }

    String primaryKeyDefinition(String table) {
        return PgCatalogProbes.constraintDefinitionsIn(ctx, List.of("nexus")).stream()
            .filter(c -> c.table().equals(table) && c.definition().startsWith("PRIMARY KEY"))
            .map(c -> c.conname() + " " + c.definition()).findFirst().orElse(null);
    }

    org.jooq.Table<?> tableOf(String table) {
        return DSL.table(DSL.name("nexus", table));
    }

    Long registryId(String name) {
        return ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT))
            .and(CATALOG_COLLECTIONS.NAME.eq(name)).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID);
    }

    static Vector vec() {
        float[] v = new float[384];
        v[0] = 1f;
        return Vector.of(v);
    }

    static byte[] digest(int k) {
        byte[] b = new byte[32];
        b[0] = (byte) (k + 1);
        b[31] = (byte) 0x5a;
        return b;
    }

    // -- one id-only writer per table: INSERT ... ON CONFLICT on the id key DO UPDATE, naming no collection name -----------

    /** Writes the row of key {@code k} of one table, by id alone, as an upsert on the table's id key; counts the rows of that key. */
    record Writer(String table, Consumer2 write, Counter rows) {
        void write(DSLContext c, int k) {
            write.accept(c, k);
        }

        long rows(DSLContext c, int k) {
            return rows.count(c, k);
        }
    }

    interface Consumer2 {
        void accept(DSLContext c, int k);
    }

    interface Counter {
        long count(DSLContext c, int k);
    }

    List<Writer> writers() {
        var now = OffsetDateTime.now();
        List<Writer> all = new ArrayList<>();
        all.add(new Writer("taxonomy_centroids", (c, k) -> c.insertInto(TAXONOMY_CENTROIDS).set(TAXONOMY_CENTROIDS.TENANT_ID, TENANT)
            .set(TAXONOMY_CENTROIDS.COLLECTION_ID, idA).set(TAXONOMY_CENTROIDS.TOPIC_ID, (long) k).set(TAXONOMY_CENTROIDS.LABEL, "l" + k)
            .set(TAXONOMY_CENTROIDS.EMBEDDING_MODEL, MODEL).set(TAXONOMY_CENTROIDS.EMBEDDING_384, vec())
            .onConflict(TAXONOMY_CENTROIDS.TENANT_ID, TAXONOMY_CENTROIDS.COLLECTION_ID, TAXONOMY_CENTROIDS.TOPIC_ID, TAXONOMY_CENTROIDS.EMBEDDING_MODEL)
            .doUpdate().set(TAXONOMY_CENTROIDS.LABEL, "u" + k).execute(),
            (c, k) -> c.fetchCount(TAXONOMY_CENTROIDS, TAXONOMY_CENTROIDS.TENANT_ID.eq(TENANT).and(TAXONOMY_CENTROIDS.TOPIC_ID.eq((long) k)))));
        all.add(new Writer("document_aspects", (c, k) -> c.insertInto(DOCUMENT_ASPECTS).set(DOCUMENT_ASPECTS.TENANT_ID, TENANT)
            .set(DOCUMENT_ASPECTS.COLLECTION_ID, idA).set(DOCUMENT_ASPECTS.SOURCE_PATH, "p" + k).set(DOCUMENT_ASPECTS.EXTRACTED_AT, now)
            .set(DOCUMENT_ASPECTS.MODEL_VERSION, "v").set(DOCUMENT_ASPECTS.EXTRACTOR_NAME, "x").set(DOCUMENT_ASPECTS.SOURCE_URI, "file:///p" + k)
            .set(DOCUMENT_ASPECTS.DOC_ID, "1.1." + (k + 1))
            .onConflict(DOCUMENT_ASPECTS.TENANT_ID, DOCUMENT_ASPECTS.COLLECTION_ID, DOCUMENT_ASPECTS.SOURCE_PATH)
            .doUpdate().set(DOCUMENT_ASPECTS.MODEL_VERSION, "u").execute(),
            (c, k) -> c.fetchCount(DOCUMENT_ASPECTS, DOCUMENT_ASPECTS.TENANT_ID.eq(TENANT).and(DOCUMENT_ASPECTS.SOURCE_PATH.eq("p" + k)))));
        all.add(new Writer("topics", (c, k) -> c.insertInto(TOPICS).set(TOPICS.TENANT_ID, TENANT).set(TOPICS.COLLECTION_ID, idA)
            .set(TOPICS.LABEL, "l" + k).set(TOPICS.CREATED_AT, now)
            .onConflict(TOPICS.TENANT_ID, TOPICS.COLLECTION_ID, TOPICS.LABEL).where(TOPICS.PARENT_ID.isNull())
            .doUpdate().set(TOPICS.CREATED_AT, now).execute(),
            (c, k) -> c.fetchCount(TOPICS, TOPICS.TENANT_ID.eq(TENANT).and(TOPICS.LABEL.eq("l" + k)))));
        all.add(new Writer("taxonomy_meta", (c, k) -> c.insertInto(TAXONOMY_META).set(TAXONOMY_META.TENANT_ID, TENANT)
            .set(TAXONOMY_META.COLLECTION_ID, k == 0 ? idA : idB)
            .onConflict(TAXONOMY_META.TENANT_ID, TAXONOMY_META.COLLECTION_ID).doNothing().execute(),
            (c, k) -> c.fetchCount(TAXONOMY_META, TAXONOMY_META.TENANT_ID.eq(TENANT).and(TAXONOMY_META.COLLECTION_ID.eq(k == 0 ? idA : idB)))));
        all.add(new Writer("document_highlights", (c, k) -> c.insertInto(DOCUMENT_HIGHLIGHTS).set(DOCUMENT_HIGHLIGHTS.TENANT_ID, TENANT)
            .set(DOCUMENT_HIGHLIGHTS.COLLECTION_ID, idA).set(DOCUMENT_HIGHLIGHTS.DOC_ID, "1.1." + (k + 1))
            .set(DOCUMENT_HIGHLIGHTS.SOURCE_URI, "u" + k).set(DOCUMENT_HIGHLIGHTS.INGESTED_AT, now)
            .onConflict(DOCUMENT_HIGHLIGHTS.TENANT_ID, DOCUMENT_HIGHLIGHTS.DOC_ID).doUpdate().set(DOCUMENT_HIGHLIGHTS.SOURCE_URI, "u" + k).execute(),
            (c, k) -> c.fetchCount(DOCUMENT_HIGHLIGHTS, DOCUMENT_HIGHLIGHTS.TENANT_ID.eq(TENANT).and(DOCUMENT_HIGHLIGHTS.DOC_ID.eq("1.1." + (k + 1))))));
        all.add(new Writer("canary_query_ring", (c, k) -> c.insertInto(CANARY_QUERY_RING).set(CANARY_QUERY_RING.TENANT_ID, TENANT)
            .set(CANARY_QUERY_RING.COLLECTION_ID, idA).set(CANARY_QUERY_RING.EMBEDDING_MODEL, MODEL).set(CANARY_QUERY_RING.EMBEDDING_384, vec())
            .set(CANARY_QUERY_RING.VECTOR_DIGEST, digest(k)).set(CANARY_QUERY_RING.ADDED_AT, now)
            .onConflict(CANARY_QUERY_RING.TENANT_ID, CANARY_QUERY_RING.COLLECTION_ID, CANARY_QUERY_RING.VECTOR_DIGEST)
            .doUpdate().set(CANARY_QUERY_RING.ADDED_AT, now).execute(),
            (c, k) -> c.fetchCount(CANARY_QUERY_RING, CANARY_QUERY_RING.TENANT_ID.eq(TENANT).and(CANARY_QUERY_RING.VECTOR_DIGEST.eq(digest(k))))));
        all.add(new Writer("catalog_documents", (c, k) -> c.insertInto(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.TENANT_ID, TENANT)
            .set(CATALOG_DOCUMENTS.TUMBLER, "9.9." + k).set(CATALOG_DOCUMENTS.TITLE, "t" + k).set(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID, idA)
            .onConflict(CATALOG_DOCUMENTS.TENANT_ID, CATALOG_DOCUMENTS.TUMBLER).doUpdate().set(CATALOG_DOCUMENTS.TITLE, "u" + k).execute(),
            (c, k) -> c.fetchCount(CATALOG_DOCUMENTS, CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT).and(CATALOG_DOCUMENTS.TUMBLER.eq("9.9." + k)))));
        all.add(new Writer("chash_remap", (c, k) -> c.insertInto(CHASH_REMAP).set(CHASH_REMAP.TENANT_ID, TENANT)
            .set(CHASH_REMAP.SOURCE_COLLECTION_ID, idA).set(CHASH_REMAP.TARGET_COLLECTION_ID, idB).set(CHASH_REMAP.OLD_ID, "o" + k)
            .set(CHASH_REMAP.NEW_CHASH, digest(k)).set(CHASH_REMAP.CREATED_AT, now).set(CHASH_REMAP.PROVENANCE, "p")
            .onConflict(CHASH_REMAP.TENANT_ID, CHASH_REMAP.SOURCE_COLLECTION_ID, CHASH_REMAP.OLD_ID)
            .doUpdate().set(CHASH_REMAP.PROVENANCE, "u").execute(),
            (c, k) -> c.fetchCount(CHASH_REMAP, CHASH_REMAP.TENANT_ID.eq(TENANT).and(CHASH_REMAP.OLD_ID.eq("o" + k)))));
        all.add(new Writer("pdf_pipeline", (c, k) -> c.insertInto(PDF_PIPELINE).set(PDF_PIPELINE.TENANT_ID, TENANT)
            .set(PDF_PIPELINE.COLLECTION_ID, idA).set(PDF_PIPELINE.CONTENT_HASH, "h" + k).set(PDF_PIPELINE.PDF_PATH, "/p" + k)
            .set(PDF_PIPELINE.STARTED_AT, now).set(PDF_PIPELINE.UPDATED_AT, now)
            .onConflict(PDF_PIPELINE.TENANT_ID, PDF_PIPELINE.CONTENT_HASH, PDF_PIPELINE.COLLECTION_ID, PDF_PIPELINE.PDF_PATH)
            .doNothing().execute(),
            (c, k) -> c.fetchCount(PDF_PIPELINE, PDF_PIPELINE.TENANT_ID.eq(TENANT).and(PDF_PIPELINE.CONTENT_HASH.eq("h" + k)))));
        all.add(new Writer("reembed_jobs", (c, k) -> {
            // one job per source: key k=0 is the source idA, k=1 the source idB (the lock admits one active job a source)
            UUID job = UUID.nameUUIDFromBytes(("p41e-" + k).getBytes());
            c.insertInto(REEMBED_JOBS).set(REEMBED_JOBS.TENANT_ID, TENANT).set(REEMBED_JOBS.JOB_ID, job).set(REEMBED_JOBS.STATE, "planned")
                .set(REEMBED_JOBS.STARTED_AT, now).set(REEMBED_JOBS.UPDATED_AT, now)
                .set(REEMBED_JOBS.SOURCE_COLLECTION_ID, k == 0 ? idA : idB).set(REEMBED_JOBS.TARGET_COLLECTION_ID, k == 0 ? idB : idA)
                .onConflict(REEMBED_JOBS.TENANT_ID, REEMBED_JOBS.JOB_ID).doUpdate().set(REEMBED_JOBS.UPDATED_AT, now).execute();
        }, (c, k) -> c.fetchCount(REEMBED_JOBS,
            REEMBED_JOBS.TENANT_ID.eq(TENANT).and(REEMBED_JOBS.JOB_ID.eq(UUID.nameUUIDFromBytes(("p41e-" + k).getBytes()))))));
        return all;
    }
}
