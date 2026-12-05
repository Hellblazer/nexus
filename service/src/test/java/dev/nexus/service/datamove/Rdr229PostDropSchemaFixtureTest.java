// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.DmlUtilsTestFixtures;
import dev.nexus.service.Rdr229CompleteStamps;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import dev.nexus.service.db.DmlUtilsInstaller;
import dev.nexus.service.db.SchemaMigrator;
import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.PgContainerHelper;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.util.ArrayList;
import java.util.List;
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
        assertThat(Rdr229PostDropSchemaFixture.dropList().stream().map(c -> c.table() + "." + c.column()).toList())
            .as("every one comes from a tsv row")
            .isSubsetOf(Rdr229CompleteStamps.checkRows().stream().map(r -> r[0] + "." + r[1]).toList());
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

            Rdr229PostDropSchemaFixture.apply(Shape.POST2, su);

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

            Rdr229PostDropSchemaFixture.apply(Shape.POST5, su);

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

            Rdr229PostDropSchemaFixture.apply(Shape.POST5, su);   // idempotent: a second call finds nothing to drop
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
            Rdr229PostDropSchemaFixture.apply(Shape.POST2, su);
            assertShape(su, Shape.POST2);
            Rdr229PostDropSchemaFixture.apply(Shape.POST5, su);
            assertShape(su, Shape.POST5);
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
            assertThatThrownBy(() -> Rdr229PostDropSchemaFixture.apply(Shape.POST5, su))
                .as("a twin that is not there").isInstanceOf(IllegalStateException.class).hasMessageContaining("idx_pdf_pipeline_id_uq");
            assertThat(columnsPresent(su)).as("nothing was dropped").hasSize(before);

            ctx(su).createUniqueIndex(DSL.name("idx_pdf_pipeline_id_uq")).on(DSL.table(DSL.name("nexus", "pdf_pipeline")),
                DSL.field(DSL.name("tenant_id")), DSL.field(DSL.name("content_hash")), DSL.field(DSL.name("collection_id")), DSL.field(DSL.name("pdf_path"))).execute();
            PgContainerHelper.runSuperuserTestChangelog(su, "db/changelog-test/db.changelog-test-rdr229-unvalidate-check.xml",
                "databasechangelog_test_rdr229_unvalidate", java.util.Map.of());
            assertThatThrownBy(() -> Rdr229PostDropSchemaFixture.apply(Shape.POST2, su))
                .as("a CHECK the stamp never validated").isInstanceOf(IllegalStateException.class).hasMessageContaining("topics_collection_id_check");
            assertThat(columnsPresent(su)).hasSize(before);
        } finally {
            pg.stop();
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

        // the name-fill triggers and their functions are gone with the columns (step 2 item 6)
        assertThat(nameFillTriggers(ctx)).as("name-fill triggers").isEmpty();
        assertThat(PgCatalogProbes.routineNamesLike(ctx, "nexus", "%\\_name\\_from\\_chunk")).as("name-fill functions").isEmpty();

        // the two views name no dropped column and still answer, with their label column and the appended id
        assertThat(ctx.fetchCount(DSL.table(DSL.name("nexus", "live_chunks")))).isZero();
        assertThat(ctx.fetchCount(DSL.table(DSL.name("nexus", "collection_vector_stats")))).isZero();
        assertThat(PgCatalogProbes.viewDefinition(ctx, "nexus", "live_chunks")).doesNotContain("c.collection <>").doesNotContain("c.collection =");
        for (String view : List.of("live_chunks", "collection_vector_stats")) {
            assertThat(PgCatalogProbes.columnNames(ctx, "nexus", view)).as(view).contains("collection", "collection_id");
        }
    }

    /** The shape is one the engine's own walk accepts: Liquibase on the migrated store applies nothing and fails on nothing. */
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

    /** Triggers of schema nexus whose function is a name-fill ({@code *_name_from_chunk}). */
    private static List<String> nameFillTriggers(DSLContext ctx) {
        var trigger = DSL.table(DSL.name("pg_catalog", "pg_trigger")).as("t");
        var proc = DSL.table(DSL.name("pg_catalog", "pg_proc")).as("p");
        var tgname = DSL.field(DSL.name("t", "tgname"), String.class);
        return ctx.select(tgname).from(trigger)
            .join(proc).on(DSL.field(DSL.name("p", "oid")).eq(DSL.field(DSL.name("t", "tgfoid"))))
            .where(DSL.field(DSL.name("p", "proname"), String.class).like("%\\_name\\_from\\_chunk", '\\'))
            .and(DSL.field(DSL.name("t", "tgisinternal"), Boolean.class).isFalse())
            .fetch(tgname);
    }
}
