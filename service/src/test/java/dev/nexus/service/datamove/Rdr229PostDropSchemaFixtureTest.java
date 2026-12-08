// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.DmlUtilsTestFixtures;
import dev.nexus.service.Rdr229LatchedStore;
import dev.nexus.service.Rdr229CompleteStamps;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import dev.nexus.service.db.DmlUtilsInstaller;
import dev.nexus.service.db.SchemaMigrator;
import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.PgContainerHelper;
import org.jooq.DSLContext;
import org.jooq.exception.DataAccessException;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * RDR-229 P4.1 Phase 0 (nexus-p2m1x.35, P41-0): {@link Rdr229PostDropSchemaFixture} produces the two post-drop shapes of a stamped store,
 * and this test reads them back from the catalog (pg_attribute, pg_constraint {@code convalidated}, pg_index {@code indisvalid}). The oracle is
 * written here, apart from the fixture: the four chunk-family tables are named as literals, and every other expectation is read from the
 * tsv's rows or from {@link ArbiterTwins}.
 *
 * <p>post2: the four chunk-family tables' name columns are gone (chunks.collection, catalog_document_chunks.collection,
 * chunk_orphaned_at.collection, topic_assignments.source_collection) and the other eleven tables' kept. post5: all 17 name columns and
 * catalog_collections.superseded_by are gone. Both keep every id twin VALID.
 *
 * <p>The shape tests run on {@link Rdr229PostDropSchemaFixture#bootPreDropStore}'s store through {@code applyShapeOnly} (no engine, so no
 * latch). {@link #aLatchedSeededStoreGoesThroughBothShapesAndKeepsItsRows} is the one test on the real starting state: the harness engine drives
 * the store to the gate 3 latch and the completed name-key drop move, rows are seeded, the engine stops, the strict {@code apply} runs.
 */
class Rdr229PostDropSchemaFixtureTest {

    private static final Set<String> CHUNK_FAMILY =
        Set.of("chunks", "catalog_document_chunks", "chunk_orphaned_at", "topic_assignments");

    // ── the drop list is read from the tsv, and the count is guarded ───────────────────────────────────────────────

    @Test
    void theDropListIsTheTsvsSeventeenNameColumnsOnFifteenTablesPlusSupersededBy() throws Exception {
        var list = Rdr229PostDropSchemaFixture.dropList();
        assertThat(list).as("17 NAME_ID columns plus catalog_collections.superseded_by").hasSize(18);
        assertThat(list.stream().map(Rdr229PostDropSchemaFixture.DropColumn::table).distinct().toList())
            .as("15 NAME_ID tables plus the registry").hasSize(16).contains("catalog_collections");
        assertThat(list).extracting(Rdr229PostDropSchemaFixture.DropColumn::column).contains("superseded_by", "physical_collection",
            "source_collection", "target_collection");
        assertThat(list).as("the id column each name column is replaced by, from the tsv's third column")
            .extracting(Rdr229PostDropSchemaFixture.DropColumn::idColumn).allMatch(c -> c.endsWith("_id"));
    }

    @Test
    void theGuardFailsWhenTheNameIdRowCountIsNotTheDesignsSeventeen() throws Exception {
        List<String[]> rows = Rdr229CompleteStamps.checkRows();
        List<String[]> oneShort = new ArrayList<>(rows);
        oneShort.removeIf(r -> r[0].equals("reembed_jobs") && r[1].equals("target_collection"));
        assertThatThrownBy(() -> Rdr229PostDropSchemaFixture.dropList(oneShort))
            .isInstanceOf(IllegalStateException.class).hasMessageContaining("17");

        List<String[]> oneMore = new ArrayList<>(rows);
        oneMore.add(new String[] {"topics", "origin_collection", "origin_collection_id", "topics_origin_collection_id_check", "NAME_ID"});
        assertThatThrownBy(() -> Rdr229PostDropSchemaFixture.dropList(oneMore))
            .isInstanceOf(IllegalStateException.class).hasMessageContaining("17");

        List<String[]> sixteenTables = new ArrayList<>(rows);
        sixteenTables.removeIf(r -> r[0].equals("pdf_pipeline"));
        sixteenTables.add(new String[] {"topics", "origin_collection", "origin_collection_id", "topics_origin_collection_id_check", "NAME_ID"});
        assertThatThrownBy(() -> Rdr229PostDropSchemaFixture.dropList(sixteenTables))
            .as("17 columns on 14 tables is not 17 on 15").isInstanceOf(IllegalStateException.class).hasMessageContaining("15");

        List<String[]> noSuperseded = new ArrayList<>(rows);
        noSuperseded.removeIf(r -> r[4].equals("SUPERSEDED"));
        assertThatThrownBy(() -> Rdr229PostDropSchemaFixture.dropList(noSuperseded))
            .isInstanceOf(IllegalStateException.class).hasMessageContaining("superseded_by");
    }

    // ── the shapes, read from the catalog ───────────────────────────────────────────────────────────────────────────

    @Test
    void post2DropsTheFourChunkFamilyNameColumnsAndKeepsTheOtherElevenAndEveryTwinValid() throws Exception {
        PostgreSQLContainer<?> pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
            assertThat(columnsPresent(su)).as("non-vacuity: the pre-drop store has every name column it should").hasSizeGreaterThanOrEqualTo(17);

            Rdr229PostDropSchemaFixture.applyShapeOnly(Shape.POST2, su);

            assertShape(su, Shape.POST2);
            assertThat(keyColumns(su, "document_aspects_tenant_col_path_uq"))
                .as("the eleven tables keep their name keys until step 4").isEqualTo("tenant_id, collection, source_path");
            assertThat(keyColumns(su, "taxonomy_meta_pk")).isEqualTo("tenant_id, collection");
            assertThat(keyColumns(su, "catalog_collections_pk")).as("the registry key is step 5's").isEqualTo("tenant_id, name");
            assertThat(columnExists(su, "catalog_collections", "superseded_by")).as("superseded_by stays until step 5").isTrue();
            assertBootsAgain(su);
        } finally {
            pg.stop();
        }
    }

    @Test
    void post5DropsAllSeventeenNameColumnsAndSupersededByAndKeepsEveryTwinValid() throws Exception {
        PostgreSQLContainer<?> pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);

            Rdr229PostDropSchemaFixture.applyShapeOnly(Shape.POST5, su);

            assertShape(su, Shape.POST5);
            assertThat(keyColumns(su, "taxonomy_meta_pk")).as("the name key went with the column").isNull();
            assertThat(keyColumns(su, "idx_taxonomy_meta_id_uq")).isEqualTo("tenant_id, collection_id");
            assertThat(keyColumns(su, "idx_canary_query_ring_id_digest_uq")).isEqualTo("tenant_id, collection_id, vector_digest");
            assertThat(keyColumns(su, "idx_chash_remap_id_old_id_uq")).isEqualTo("tenant_id, source_collection_id, old_id");
            assertThat(keyColumns(su, "idx_chunk_orphaned_at_id_chash_uq")).isEqualTo("tenant_id, collection_id, chash");
            assertThat(keyColumns(su, "taxonomy_centroids_pk")).isEqualTo("tenant_id, collection_id, topic_id, embedding_model");
            assertThat(keyColumns(su, "catalog_collections_pk")).isEqualTo("tenant_id, collection_id");
            assertThat(PgCatalogProbes.indexDef(ctx(su), "nexus", "idx_catalog_collections_live_label"))
                .as("the live-label index is re-created over the id").contains("superseded_by_id IS NULL");
            assertThat(PgCatalogProbes.constraintExists(ctx(su), "catalog_collections_tenant_name_model_uq")).isFalse();

            Rdr229PostDropSchemaFixture.applyShapeOnly(Shape.POST5, su);   // idempotent: a second call finds nothing to drop
            assertShape(su, Shape.POST5);
            assertBootsAgain(su);
        } finally {
            pg.stop();
        }
    }

    @Test
    void post5IsReachableFromPost2OnTheSameStore() throws Exception {
        PostgreSQLContainer<?> pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
            Rdr229PostDropSchemaFixture.applyShapeOnly(Shape.POST2, su);
            assertShape(su, Shape.POST2);
            var stalePost2 = survivingStep4(staleNames(su));
            Rdr229PostDropSchemaFixture.applyShapeOnly(Shape.POST5, su);
            assertShape(su, Shape.POST5);
            assertThat(staleNames(su)).as("more columns dropped, no fewer stale bodies").containsAll(stalePost2);
        } finally {
            pg.stop();
        }
    }

    @Test
    void aStoreWhoseTwinIsMissingOrWhoseCheckIsUnvalidatedIsRefusedAndLeftAlone() throws Exception {
        PostgreSQLContainer<?> pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
            int before = columnsPresent(su).size();

            PgContainerHelper.dropIndex(su, "nexus", "idx_pdf_pipeline_id_uq");
            assertThatThrownBy(() -> Rdr229PostDropSchemaFixture.applyShapeOnly(Shape.POST5, su))
                .as("a twin that is not there").isInstanceOf(IllegalStateException.class).hasMessageContaining("idx_pdf_pipeline_id_uq");
            assertThat(columnsPresent(su)).as("nothing was dropped").hasSize(before);

            ctx(su).createUniqueIndex(DSL.name("idx_pdf_pipeline_id_uq")).on(DSL.table(DSL.name("nexus", "pdf_pipeline")),
                DSL.field(DSL.name("tenant_id")), DSL.field(DSL.name("content_hash")), DSL.field(DSL.name("collection_id")), DSL.field(DSL.name("pdf_path"))).execute();
            PgContainerHelper.runSuperuserTestChangelog(su, "db/changelog-test/db.changelog-test-rdr229-unvalidate-check.xml",
                "databasechangelog_test_rdr229_unvalidate", java.util.Map.of());
            assertThatThrownBy(() -> Rdr229PostDropSchemaFixture.applyShapeOnly(Shape.POST2, su))
                .as("a CHECK the stamp never validated").isInstanceOf(IllegalStateException.class).hasMessageContaining("topics_collection_id_check");
            assertThat(columnsPresent(su)).hasSize(before);
        } finally {
            pg.stop();
        }
    }

    @Test
    void aStoreThatNeverLatchedIsRefusedBeforeAnyDdl_andAHalfLatchedOneIsToo() throws Exception {
        PostgreSQLContainer<?> pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
            int before = columnsPresent(su).size();
            assertThat(before).as("non-vacuity").isGreaterThanOrEqualTo(17);

            assertThatThrownBy(() -> Rdr229PostDropSchemaFixture.apply(Shape.POST2, su))
                .as("no gate 3 latch row").isInstanceOf(IllegalStateException.class).hasMessageContaining("not latched");
            assertThatThrownBy(() -> Rdr229PostDropSchemaFixture.apply(Shape.POST5, su))
                .isInstanceOf(IllegalStateException.class).hasMessageContaining("not latched");
            assertThat(columnsPresent(su)).as("nothing was dropped").hasSize(before);

            // a latch row alone is not the starting state: the drop move must have completed. The row is written here to test the refusal only;
            // no shape is applied to this store
            dev.nexus.service.datamove.CompletionCheck.insertLatch(ctx(su), dev.nexus.service.datamove.CompletionCheck.GATE3, "test", false);
            assertThatThrownBy(() -> Rdr229PostDropSchemaFixture.apply(Shape.POST2, su))
                .as("latched, drop move not complete").isInstanceOf(IllegalStateException.class).hasMessageContaining(NameKeyDropMove.LABEL);
            assertThat(columnsPresent(su)).hasSize(before);
        } finally {
            pg.stop();
        }
    }

    @Test
    void aStoreAlreadyPastTheShapeIsRefused_andAnAbsentIdCheckIsNotStamped() throws Exception {
        PostgreSQLContainer<?> pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);

            // an id CHECK that is not on its table while the name column is: never stamped (before, the null read passed)
            ctx(su).alterTable(DSL.table(DSL.name("nexus", "topics"))).dropConstraint(DSL.name("topics_collection_id_check")).execute();
            assertThatThrownBy(() -> Rdr229PostDropSchemaFixture.applyShapeOnly(Shape.POST2, su))
                .as("an absent CHECK where the name column is").isInstanceOf(IllegalStateException.class)
                .hasMessageContaining("topics_collection_id_check").hasMessageContaining("absent");
        } finally {
            pg.stop();
        }

        PostgreSQLContainer<?> pg2 = BootedSchema.startContainer();
        try (Connection su = pg2.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
            Rdr229PostDropSchemaFixture.applyShapeOnly(Shape.POST5, su);
            assertThatThrownBy(() -> Rdr229PostDropSchemaFixture.applyShapeOnly(Shape.POST2, su))
                .as("POST2 on a POST5 store: a shape cannot be put back").isInstanceOf(IllegalStateException.class)
                .hasMessageContaining("already past POST2");
            assertShape(su, Shape.POST5);
        } finally {
            pg2.stop();
        }
    }

    @Test
    void aPciIndexOverANamePredicateIsRefusedBecauseDropColumnWouldTakeItSilently() throws Exception {
        PostgreSQLContainer<?> pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
            assertThat(PgCatalogProbes.indexesIn(ctx(su), List.of("nexus")).stream().filter(i -> i.indexname().startsWith("pci_")))
                .as("a store the harness reaches has no PCI index (it runs no reconciler): the guard is for a store that has one").isEmpty();
            int before = columnsPresent(su).size();
            ctx(su).createIndex(DSL.name("pci_p41_probe")).on(DSL.table(DSL.name("nexus", "chunks")), DSL.field(DSL.name("tenant_id")))
                .where(DSL.field(DSL.name("collection"), String.class).eq("probe")).execute();

            assertThatThrownBy(() -> Rdr229PostDropSchemaFixture.applyShapeOnly(Shape.POST2, su))
                .isInstanceOf(IllegalStateException.class).hasMessageContaining("pci_p41_probe").hasMessageContaining("silently");
            assertThat(columnsPresent(su)).as("nothing was dropped").hasSize(before);
        } finally {
            pg.stop();
        }
    }

    /**
     * The one test on P4.1's real starting state, with rows: the harness engine (the real walk, the real passes, the real worker) latches gate 3 and
     * completes {@code rdr229-name-key-drop}; a tenant is seeded (a live registry row, a tombstoned one, a chunk, a manifest row, an orphaned_at
     * row, topics, assignments, taxonomy rows); the engine stops; the strict {@code apply} runs POST2 then POST5. Every table keeps its rows, the
     * tombstone keeps its successor's id, and both shapes pass the catalog oracle.
     */
    @Test
    void aLatchedSeededStoreGoesThroughBothShapesAndKeepsItsRows() throws Exception {
        String live = "knowledge__p41seed__minilm-l6-v2-384__v2";
        String tombstone = "knowledge__p41seed__minilm-l6-v2-384__v1";
        try (var store = Rdr229LatchedStore.reach()) {
            var world = store.seedWorld("p41-seed", live, tombstone);
            store.stopEngine();
            try (Connection su = store.superuser()) {
                Map<String, Integer> before = rowCounts(su, world.tenant());
                for (String t : List.of("catalog_collections", "chunks", "catalog_document_chunks", "chunk_orphaned_at", "topics", "topic_assignments",
                    "taxonomy_meta", "taxonomy_centroids", "catalog_documents")) {
                    assertThat(before.get(t)).as("non-vacuity: the seed put a row in %s", t).isGreaterThan(0);
                }
                assertThat(before.get("catalog_collections")).as("a live row and a tombstone").isEqualTo(2);
                assertThat(supersededById(su, world.tenant(), world.tombstone())).as("the tombstone names its successor").isEqualTo(world.liveId());

                Rdr229PostDropSchemaFixture.apply(Shape.POST2, su);
                assertShape(su, Shape.POST2);
                assertThat(rowCounts(su, world.tenant())).as("POST2 loses no row").isEqualTo(before);
                assertThat(supersededById(su, world.tenant(), world.tombstone())).isEqualTo(world.liveId());
                assertThat(ctx(su).fetchCount(DSL.table(DSL.name("nexus", "live_chunks")), DSL.field(DSL.name("tenant_id"), String.class).eq(world.tenant())))
                    .as("the live view reads the seeded chunk through the registry").isEqualTo(1);
                assertThat(ctx(su).select(DSL.field(DSL.name("collection"), String.class)).from(DSL.table(DSL.name("nexus", "live_chunks")))
                    .where(DSL.field(DSL.name("tenant_id"), String.class).eq(world.tenant())).fetchOne(0, String.class)).isEqualTo(live);
                // the positive control for staleBodies: a stale statement trigger really does fail, on the zero-row statement or the real one
                assertThatThrownBy(() -> ctx(su).deleteFrom(DSL.table(DSL.name("nexus", "catalog_document_chunks")))
                    .where(DSL.field(DSL.name("tenant_id"), String.class).eq(world.tenant())).execute())
                    .as("a manifest write on the fixture (the stale stamp_chunks_on_manifest_delete body, Phase C's)")
                    .isInstanceOfSatisfying(DataAccessException.class, e -> assertThat(e.sqlState()).isEqualTo("42703"));
                assertThat(rowCounts(su, world.tenant())).as("the failed statement changed nothing").isEqualTo(before);
                var stalePost2 = survivingStep4(staleNames(su));

                store.restartEngine();
                // not a 2xx of /v1/status (it answers 200 while the completion check cannot read the schema): the sample and the floor
                assertThat(store.awaitCompletion(java.time.Duration.ofSeconds(60))).as("the engine boots over POST2 and its completion check reads the schema (waited up to 60 s)")
                    .isNotNull();
                assertThat(store.awaitBootFloorHeld(java.time.Duration.ofSeconds(60))).as("and its boot floor holds").isTrue();
                store.stopEngine();

                Rdr229PostDropSchemaFixture.apply(Shape.POST5, su);
                assertShape(su, Shape.POST5);
                assertThat(rowCounts(su, world.tenant())).as("POST5 loses no row").isEqualTo(before);
                assertThat(ctx(su).select(DSL.field(DSL.name("superseded_by_id"), Long.class)).from(DSL.table(DSL.name("nexus", "catalog_collections")))
                    .where(DSL.field(DSL.name("tenant_id"), String.class).eq(world.tenant()))
                    .and(DSL.field(DSL.name("name"), String.class).eq(world.tombstone())).fetchOne(0, Long.class)).isEqualTo(world.liveId());
                assertThat(staleNames(su)).containsAll(stalePost2);
            }
        }
    }

    // -- the oracle ---------------------------------------------------------------------------------------------------

    private static void assertShape(Connection su, Shape shape) throws Exception {
        DSLContext ctx = ctx(su);
        List<String[]> rows = Rdr229CompleteStamps.checkRows();
        Set<String> dropped = new TreeSet<>();
        for (String[] r : rows) {
            boolean nameId = r[4].equals("NAME_ID");
            boolean superseded = r[4].equals("SUPERSEDED");
            if ((nameId && (shape == Shape.POST5 || CHUNK_FAMILY.contains(r[0]))) || (superseded && shape == Shape.POST5)) {
                dropped.add(r[0] + "." + r[1]);
            }
        }
        assertThat(dropped).as("%s drops %s", shape, shape == Shape.POST2 ? "4 columns" : "17 columns and superseded_by")
            .hasSize(shape == Shape.POST2 ? 4 : 18);

        // columns: every name column of the tsv, present exactly when the shape keeps it; every id column present
        int examined = 0;
        for (String[] r : rows) {
            if (!(r[4].equals("NAME_ID") || r[4].equals("SUPERSEDED")) || !tableExists(su, r[0])) {
                continue;   // aspect_extraction_queue is absent on a stamped fresh store (the tsv header)
            }
            examined++;
            assertThat(columnExists(su, r[0], r[1])).as("%s %s.%s", shape, r[0], r[1]).isEqualTo(!dropped.contains(r[0] + "." + r[1]));
            assertThat(columnExists(su, r[0], r[2])).as("%s keeps the id column %s.%s", shape, r[0], r[2]).isTrue();
        }
        assertThat(examined).as("non-vacuity: 16 NAME_ID columns on the store's tables, plus superseded_by").isGreaterThanOrEqualTo(17);

        // CHECKs: a name column's CHECK goes with the column and is validated while the column stays; the id-only guards stay validated
        int checks = 0;
        for (String[] r : rows) {
            if (r[3].equals("-") || !tableExists(su, r[0])) {
                continue;
            }
            Boolean validated = PgCatalogProbes.constraintValidated(ctx, r[3]);
            if (r[4].equals("NOT_NULL") || !dropped.contains(r[0] + "." + r[1])) {
                assertThat(validated).as("%s: %s present and validated", shape, r[3]).isTrue();
                checks++;
            } else {
                assertThat(validated).as("%s: %s went with %s", shape, r[3], r[1]).isNull();
            }
        }
        assertThat(checks).as("non-vacuity: the two id guards at least").isGreaterThanOrEqualTo(2);

        // twins: every id twin of the arbiter list has a VALID unique index on exactly its id columns, and the pass agrees
        for (ArbiterTwins a : ArbiterTwins.ALL) {
            assertThat(tableExists(su, a.table())).isTrue();
            assertThat(IdIndexCatalogReads.uniqueIndexes(ctx).stream().filter(i -> i.table().equals(a.table())).map(IdIndexCatalogReads.UniqueIndex::keyColumns))
                .as("%s: a VALID unique index on the id key", a.table()).contains(a.idColumns());
        }
        assertThat(IdUniqueIndexPass.allValid(ctx)).as("IdUniqueIndexPass.allValid").isTrue();
        assertThat(invalidIndexes(ctx)).as("no invalid index in schema nexus").isEmpty();

        // foreign keys: the name FKs are gone in both shapes (P3.7's state); the id FKs stay; the manifest key is the renamed id key
        for (String gone : List.of("chunks_collection_fk", "topics_collection_fk", "taxonomy_meta_collection_fk", "document_aspects_collection_fk",
            "canary_query_ring_collection_fk", "document_highlights_collection_fk", "topic_assignments_collection_fk", "chunk_orphaned_at_chunk_fk",
            "topic_assignments_chunk_fk", "fk_catalog_chunks_chunk_id")) {
            assertThat(PgCatalogProbes.constraintExists(ctx, gone)).as("%s is gone", gone).isFalse();
        }
        for (String kept : List.of("chunks_collection_id_fk", "topics_collection_id_fk", "taxonomy_meta_collection_id_fk",
            "document_aspects_collection_id_fk", "canary_query_ring_collection_id_fk", "document_highlights_collection_id_fk",
            "topic_assignments_source_collection_id_fk", "chunk_orphaned_at_chunk_id_fk", "topic_assignments_chunk_id_fk")) {
            var fk = PgCatalogProbes.foreignKey(ctx, "nexus", kept);
            assertThat(fk).as("%s stays", kept).isNotNull();
            assertThat(fk.convalidated()).as("%s validated", kept).isTrue();
        }
        var manifestKey = PgCatalogProbes.foreignKey(ctx, "nexus", "fk_catalog_chunks_chunk");
        assertThat(manifestKey).as("the manifest key: the id key under the old name").isNotNull();
        assertThat(manifestKey.condeferrable()).as("DEFERRABLE").isTrue();
        assertThat(manifestKey.condeferred()).as("INITIALLY IMMEDIATE").isFalse();
        assertThat(manifestKey.convalidated()).as("validated").isTrue();
        assertThat(constraintDefinition(ctx, "catalog_document_chunks", "fk_catalog_chunks_chunk")).contains("(tenant_id, collection_id, chash, embedding_model)");

        // keys of the chunk family (Q1: no primary key on chunks, the id UNIQUE is the row key)
        assertThat(PgCatalogProbes.constraintCountByType(ctx, "nexus", "chunks", "p")).as("chunks has no PK (Q1)").isZero();
        assertThat(keyColumns(su, "chunks_cid_uq")).isEqualTo("tenant_id, collection_id, chash, embedding_model");
        assertThat(constraintDefinition(ctx, "chunk_orphaned_at", "idx_chunk_orphaned_at_id_chash_uq"))
            .as("chunk_orphaned_at's primary key is the twin, under its name").isEqualTo("PRIMARY KEY (tenant_id, collection_id, chash)");
        assertThat(PgCatalogProbes.columnNotNull(ctx, "nexus", "catalog_document_chunks", "collection_id")).isTrue();

        // primary keys (contype p): where the name key was the primary key, the shape says which key it is now. A twin's index existing is not
        // that: the twin exists before promotion, so this reads the constraint
        for (String table : List.of("taxonomy_meta", "canary_query_ring", "chash_remap", "chunk_orphaned_at", "taxonomy_centroids")) {
            ArbiterTwins a = ArbiterTwins.ALL.stream().filter(t -> t.table().equals(table)).findFirst().orElseThrow();
            boolean promoted = shape == Shape.POST5 || table.equals("chunk_orphaned_at");
            assertThat(primaryKey(ctx, table)).as("%s: the primary key in %s", table, shape)
                .isEqualTo("PRIMARY KEY (" + (promoted ? a.idColumns() : a.nameColumns()) + ")");
        }

        // the registry's live indexes: POST5 re-creates both over the id and the lifecycle predicate (a missing re-creation is DROP COLUMN's silent loss)
        String liveTuple = PgCatalogProbes.indexDef(ctx, "nexus", "catalog_collections_live_tuple_uq");
        String liveLabel = PgCatalogProbes.indexDef(ctx, "nexus", "idx_catalog_collections_live_label");
        assertThat(liveTuple).as("%s: catalog_collections_live_tuple_uq", shape).isNotNull().contains("UNIQUE").contains("quarantine");
        assertThat(liveLabel).as("%s: idx_catalog_collections_live_label", shape).isNotNull().contains("UNIQUE");
        if (shape == Shape.POST5) {
            assertThat(liveTuple).contains("superseded_by_id IS NULL").contains("lifecycle_state").doesNotContain("superseded_by = ");
            assertThat(keyColumns(su, "catalog_collections_live_tuple_uq")).isEqualTo("tenant_id, content_type, owner_id, embedding_model, model_version");
            assertThat(liveLabel).contains("superseded_by_id IS NULL").doesNotContain("superseded_by = ");
        } else {
            assertThat(liveTuple).as("POST2 keeps the registry's own predicate").contains("superseded_by = ");
        }

        // the name-fill triggers go with their table's name column: step 2 (item 6) drops the chunk family's (vectors-079's three and the four W-B
        // triggers), step 4 the other eleven tables' W-B triggers, so POST2 still has those eleven (a restore into it fires them) and POST5 has none
        List<String> eleven = Rdr229PostDropSchemaFixture.elevenNameFromIdFunctions();
        if (shape == Shape.POST2) {
            assertThat(nameFillTriggerFunctions(ctx)).as("POST2: the eleven tables' W-B triggers survive step 2, the chunk family's are gone")
                .containsExactlyInAnyOrderElementsOf(eleven.stream().filter(f -> PgCatalogProbes.tableExists(ctx, "nexus", f.substring(0, f.length() - "_name_from_id".length()))).toList())
                .hasSizeGreaterThanOrEqualTo(10);
        } else {
            assertThat(nameFillTriggerFunctions(ctx)).as("POST5: step 4 dropped the eleven tables' W-B triggers too").isEmpty();
            for (String pattern : Rdr229PostDropSchemaFixture.NAME_FILL_FUNCTION_PATTERNS) {
                assertThat(PgCatalogProbes.routineNamesLike(ctx, "nexus", pattern)).as("name-fill functions " + pattern).isEmpty();
            }
        }

        // the two views still answer with their label column and the appended id, and keep security_invoker (a CREATE OR REPLACE without it resets
        // the option, and a view that runs as its owner bypasses tenant RLS). That no view names a dropped column is DROP COLUMN RESTRICT's own
        // check, which the apply ran.
        assertThat(ctx.fetchCount(DSL.table(DSL.name("nexus", "live_chunks")))).as("the query runs (a stale view fails it)").isGreaterThanOrEqualTo(0);
        assertThat(ctx.fetchCount(DSL.table(DSL.name("nexus", "collection_vector_stats")))).isGreaterThanOrEqualTo(0);
        for (String view : List.of("live_chunks", "collection_vector_stats")) {
            assertThat(PgCatalogProbes.columnNames(ctx, "nexus", view)).as(view).contains("collection", "collection_id");
            assertThat(PgCatalogProbes.relOptions(ctx, "nexus", view)).as("%s: pg_class.reloptions in %s", view, shape).contains("security_invoker=true");
        }

        // the inventory of bodies this fixture does not redefine: non-empty in both shapes, and the manifest statement triggers are on it
        assertThat(staleNames(su)).as("%s: staleBodies", shape).isNotEmpty().anyMatch(n -> n.startsWith("clear_orphaned_on_manifest_insert("))
            .anyMatch(n -> n.startsWith("stamp_chunks_on_manifest_delete(")).anyMatch(n -> n.startsWith("stamp_chunks_on_manifest_update("));
    }

    /**
     * The walk over the shape is inert: Liquibase on the migrated store applies nothing and fails on nothing. This is weaker than it reads: every
     * changeset is already recorded in databasechangelog, so it can fail only for a runAlways changeset (the grants) or a changeset not yet
     * recorded that names a dropped column. It does NOT show the shape is bootable by the engine; the latched test's restart (the completion result and the boot floor) and a stage B IT do.
     */
    private static void assertBootsAgain(Connection su) throws Exception {
        DSLContext ctx = ctx(su);
        var changelog = DSL.table(DSL.name("public", "databasechangelog"));
        int before = ctx.fetchCount(changelog);
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(su.getMetaData().getURL());
        cfg.setUsername(DmlUtilsTestFixtures.ADMIN);
        cfg.setPassword(DmlUtilsTestFixtures.ADMIN_PASSWORD);
        cfg.setMaximumPoolSize(1);
        try (var admin = new HikariDataSource(cfg)) {
            SchemaMigrator.migrate(admin, new DmlUtilsInstaller(true));
        }
        assertThat(ctx.fetchCount(changelog)).as("the walk over the shape applies nothing").isEqualTo(before);
    }

    // -- catalog reads --------------------------------------------------------------------------------------------------

    private static DSLContext ctx(Connection su) {
        return DSL.using(su, SQLDialect.POSTGRES);
    }

    private static boolean tableExists(Connection su, String table) {
        return PgCatalogProbes.tableExists(ctx(su), "nexus", table);
    }

    private static boolean columnExists(Connection su, String table, String column) {
        return PgCatalogProbes.columnExists(ctx(su), "nexus", table, column);
    }

    /** Every {@code table.column} of the tsv's name columns that is present on a table of the store. */
    private static List<String> columnsPresent(Connection su) throws Exception {
        List<String> out = new ArrayList<>();
        for (String[] r : Rdr229CompleteStamps.checkRows()) {
            if ((r[4].equals("NAME_ID") || r[4].equals("SUPERSEDED")) && tableExists(su, r[0]) && columnExists(su, r[0], r[1])) {
                out.add(r[0] + "." + r[1]);
            }
        }
        return out;
    }

    /** {@code pg_get_constraintdef} of the table's primary key, or null when it has none. */
    private static String primaryKey(DSLContext ctx, String table) {
        return PgCatalogProbes.constraintDefinitionsIn(ctx, List.of("nexus")).stream()
            .filter(c -> c.table().equals(table) && c.definition().startsWith("PRIMARY KEY")).map(PgCatalogProbes.ConstraintDefinition::definition)
            .findFirst().orElse(null);
    }

    /** The stale names less the eleven tables' W-B name-from-id functions: at POST2 their triggers survive and step 4 drops them with their function, so those leave the list. */
    private static List<String> survivingStep4(List<String> names) {
        List<String> eleven = Rdr229PostDropSchemaFixture.elevenNameFromIdFunctions();
        return names.stream().filter(n -> eleven.stream().noneMatch(f -> n.startsWith(f + "("))).toList();
    }

    /** The identities of {@link Rdr229PostDropSchemaFixture#staleBodies}, in order. */
    private static List<String> staleNames(Connection su) {
        return Rdr229PostDropSchemaFixture.staleBodies(ctx(su)).stream().map(Rdr229PostDropSchemaFixture.StaleBody::function).toList();
    }

    private static final List<String> COUNTED_TABLES = List.of("catalog_collections", "chunks", "catalog_document_chunks", "chunk_orphaned_at",
        "topics", "topic_assignments", "taxonomy_meta", "taxonomy_centroids", "catalog_documents", "document_aspects", "document_highlights");

    /** Row counts of one tenant, by table. */
    private static Map<String, Integer> rowCounts(Connection su, String tenant) {
        Map<String, Integer> out = new LinkedHashMap<>();
        for (String t : COUNTED_TABLES) {
            out.put(t, ctx(su).fetchCount(DSL.table(DSL.name("nexus", t)), DSL.field(DSL.name("tenant_id"), String.class).eq(tenant)));
        }
        return out;
    }

    private static Long supersededById(Connection su, String tenant, String name) {
        return ctx(su).select(DSL.field(DSL.name("superseded_by_id"), Long.class)).from(DSL.table(DSL.name("nexus", "catalog_collections")))
            .where(DSL.field(DSL.name("tenant_id"), String.class).eq(tenant)).and(DSL.field(DSL.name("name"), String.class).eq(name)).fetchOne(0, Long.class);
    }

    private static final Pattern INDEX_COLUMNS = Pattern.compile("USING \\w+ \\(([^)]*)\\)");

    /** The key columns of the index of this name, in key order, comma-separated; null when there is none. */
    private static String keyColumns(Connection su, String index) {
        String def = PgCatalogProbes.indexDef(ctx(su), "nexus", index);
        if (def == null) {
            return null;
        }
        Matcher m = INDEX_COLUMNS.matcher(def);
        assertThat(m.find()).as("a key column list in %s", def).isTrue();
        return m.group(1);
    }

    private static String constraintDefinition(DSLContext ctx, String table, String constraint) {
        return PgCatalogProbes.constraintDefinitionsIn(ctx, List.of("nexus")).stream()
            .filter(c -> c.table().equals(table) && c.conname().equals(constraint)).map(PgCatalogProbes.ConstraintDefinition::definition)
            .findFirst().orElse(null);
    }

    /** Indexes of schema nexus with {@code indisvalid} false. */
    private static List<String> invalidIndexes(DSLContext ctx) {
        var index = DSL.table(DSL.name("pg_catalog", "pg_index")).as("i");
        var cls = DSL.table(DSL.name("pg_catalog", "pg_class")).as("c");
        var nsp = DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n");
        var relname = DSL.field(DSL.name("c", "relname"), String.class);
        return ctx.select(relname).from(index)
            .join(cls).on(DSL.field(DSL.name("c", "oid")).eq(DSL.field(DSL.name("i", "indexrelid"))))
            .join(nsp).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("c", "relnamespace"))))
            .where(DSL.field(DSL.name("n", "nspname"), String.class).eq("nexus"))
            .and(DSL.field(DSL.name("i", "indisvalid"), Boolean.class).isFalse())
            .fetch(relname);
    }

    /** The functions of the name-fill triggers of schema nexus ({@code *_name_from_chunk} or {@code *_name_from_id}), one per original trigger (a partition's clone is not counted). */
    private static List<String> nameFillTriggerFunctions(DSLContext ctx) {
        var trigger = DSL.table(DSL.name("pg_catalog", "pg_trigger")).as("t");
        var proc = DSL.table(DSL.name("pg_catalog", "pg_proc")).as("p");
        var proname = DSL.field(DSL.name("p", "proname"), String.class);
        return ctx.selectDistinct(proname).from(trigger)
            .join(proc).on(DSL.field(DSL.name("p", "oid")).eq(DSL.field(DSL.name("t", "tgfoid"))))
            .where(proname.like("%\\_name\\_from\\_chunk", '\\').or(proname.like("%\\_name\\_from\\_id", '\\')))
            .and(DSL.field(DSL.name("t", "tgisinternal"), Boolean.class).isFalse())
            .and(DSL.field(DSL.name("t", "tgparentid"), Long.class).eq(0L))
            .fetch(proname);
    }
}
