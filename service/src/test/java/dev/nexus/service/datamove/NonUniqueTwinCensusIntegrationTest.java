// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.BootWorkRegistry;
import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.datamove.NonUniqueTwinCensus.DropColumn;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.SQLDialect;
import org.jooq.Table;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.sql.Connection;
import java.time.Clock;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.function.Function;

/**
 * RDR-229 P4.1 step 0, A1 (nexus-p2m1x.35; T2 nexus rdr229-p41-a1-twin-critique-2026-12-05, C1(3)): {@link NonUniqueTwinCensus}, the census of the plain
 * indexes that go with a dropped name column, on the real migrated schema with {@link IdUniqueIndexPass} having built its twins. The census is a main-code
 * check with a drop list as its parameter, so P41DropPass (the whole of {@link NonUniqueTwinCensus#P41_FULL}) and the step-4 changeset preconditions (the
 * tables each drops) call the one rule; here it is shown green on the full list, red when either index C1 found loses its answer, red on a synthetic
 * name-keyed index, and blind to a table outside a step's list.
 */
class NonUniqueTwinCensusIntegrationTest extends DataMoveIntegrationBase {

    private static final String SYNTHETIC = "idx_synthetic_name_keyed";
    private static final String CATALOG_TWIN = "idx_catalog_documents_collection_id";
    private static final String CATALOG_NAME_INDEX = "idx_catalog_documents_collection";
    private static final String TOPICS_NAME_INDEX = "idx_topics_tenant_collection_count";
    private static final String ASPECTS_NAME_INDEX = "idx_doc_aspects_collection";

    /** Step 2's tables: the chunk family, whose name columns drop in the drop move's on_complete (design section 6). */
    private static final Set<String> STEP2_TABLES = Set.of("chunks", "catalog_document_chunks", "chunk_orphaned_at", "topic_assignments");
    private static final List<DropColumn> STEP2 = NonUniqueTwinCensus.P41_FULL.stream().filter(d -> STEP2_TABLES.contains(d.table())).toList();

    @BeforeEach
    void theWaitedChangesetsHaveRunAndThePassHasBuilt() {
        IdIndexCatalogReads.recordWaitedChangesets(ctx());   // the state after P3.5b's form-A boot: every twin may be built
        var r = new IdUniqueIndexPass(adminConnection, new BootWorkRegistry(Clock.systemUTC()), () -> true).runOnce();
        assertThat(r.corrupt()).isEmpty();
        assertThat(IdUniqueIndexPass.allValid(ctx())).as("premise: every twin of the pass is built and VALID").isTrue();
    }

    @AfterEach
    void dropTheIndexes() throws Exception {
        IdUniqueIndexPass.forgetHeld();
        IdIndexCatalogReads.forgetWaitedChangesets(ctx());
        withSearchPath(d -> {
            d.dropIndexIfExists(DSL.name(SYNTHETIC)).execute();
            d.dropIndexIfExists(DSL.name(SYNTHETIC + "_id")).execute();
            for (IdUniqueIndexPass.Spec s : IdUniqueIndexPass.SPECS) {
                d.dropIndexIfExists(DSL.name(s.index())).execute();
            }
            return 0;
        });
    }

    /** Runs {@code work} on a fresh superuser connection with schema nexus on the path (jOOQ renders an index name without its schema). */
    private <T> T withSearchPath(Function<DSLContext, T> work) throws Exception {
        try (Connection conn = pg.createConnection("")) {
            conn.setAutoCommit(true);
            var d = DSL.using(conn, SQLDialect.POSTGRES);
            d.set(DSL.name("search_path"), DSL.inline("nexus")).execute();
            return work.apply(d);
        }
    }

    private static Field<Object> column(String name) {
        return DSL.field(DSL.name(name));
    }

    private static Table<?> table(String name) {
        return DSL.table(DSL.name("nexus", name));
    }

    private void createIndex(String name, String table, org.jooq.Condition where, String... columns) throws Exception {
        withSearchPath(d -> {
            var on = d.createIndex(DSL.name(name)).on(table(table), java.util.Arrays.stream(columns).map(NonUniqueTwinCensusIntegrationTest::column).toList());
            return where == null ? on.execute() : on.where(where).execute();
        });
    }

    private static List<String> names(List<NonUniqueTwinCensus.Finding> findings) {
        return findings.stream().map(NonUniqueTwinCensus.Finding::index).toList();
    }

    @Test
    void theDropListIsTheDesigns_seventeenNameColumnsOnFifteenTablesAndTheRegistrysSupersededBy() {
        var full = NonUniqueTwinCensus.P41_FULL;
        assertThat(full).hasSize(18);
        assertThat(full.stream().filter(d -> !d.table().equals("catalog_collections")).map(DropColumn::table).distinct()).hasSize(15);
        assertThat(full).contains(new DropColumn("catalog_collections", "superseded_by"), new DropColumn("catalog_documents", "physical_collection"),
            new DropColumn("topic_assignments", "source_collection"), new DropColumn("chash_remap", "target_collection"));
        assertThat(new DropColumn("topic_assignments", "source_collection").idColumn()).isEqualTo("source_collection_id");
        assertThat(STEP2).as("step 2's list: the four chunk-family columns").hasSize(4);
    }

    @Test
    void theFullListIsGreen_andTheCensusLooksAtTheIndexesC1Named() throws Exception {
        assertThat(IdUniqueIndexPass.SPECS.stream().map(IdUniqueIndexPass.Spec::index)).as("the catalog_documents twin is a Spec").contains(CATALOG_TWIN);
        var ctx = ctx();
        assertThat(NonUniqueTwinCensus.nameHolding(ctx, NonUniqueTwinCensus.P41_FULL))
            .as("non-vacuity: the census read the name-holding plain indexes of the live schema, among them the three C1 and A1 are about")
            .contains("idx_ta_tenant_by_source", CATALOG_NAME_INDEX, TOPICS_NAME_INDEX, "idx_catalog_documents_collection_live", "idx_catalog_documents_sensitive_live",
                "idx_catalog_chunks_collection");
        assertThat(NonUniqueTwinCensus.unsupported(ctx, NonUniqueTwinCensus.P41_FULL)).as("every name-holding plain index has a twin or a reason").isEmpty();
        try (Connection conn = pg.createConnection("")) {
            assertThat(NonUniqueTwinCensus.unsupported(conn, NonUniqueTwinCensus.P41_FULL)).as("the Connection form is the same census").isEmpty();
        }
    }

    @Test
    void everyExemptionNamesAnIndexTheCensusStillLooksAt() {
        assertThat(NonUniqueTwinCensus.nameHolding(ctx(), NonUniqueTwinCensus.P41_FULL)).as("no stale exemption").containsAll(NonUniqueTwinCensus.EXEMPT.keySet());
        NonUniqueTwinCensus.EXEMPT.forEach((index, reason) -> assertThat(reason).as(index + " has a reason").isNotBlank());
    }

    /** C1(1): idx_catalog_documents_collection has readers with no live predicate (the deleted-document and purge paths); its twin is the full id index. */
    @Test
    void theCatalogDocumentsTwinIsRequired_removedItTurnsTheFullListRed() throws Exception {
        assertThat(PgCatalogProbes.indexDef(ctx(), "nexus", CATALOG_TWIN)).as("the Spec builds it on the id key, with no predicate")
            .endsWith("INDEX " + CATALOG_TWIN + " ON nexus.catalog_documents USING btree (tenant_id, physical_collection_id)");
        assertThat(NonUniqueTwinCensus.unsupported(ctx(), NonUniqueTwinCensus.P41_FULL)).isEmpty();

        withSearchPath(d -> d.dropIndex(DSL.name(CATALOG_TWIN)).execute());

        var findings = NonUniqueTwinCensus.unsupported(ctx(), NonUniqueTwinCensus.P41_FULL);
        assertThat(names(findings)).as("the name index is left with no id form").containsExactly(CATALOG_NAME_INDEX);
        assertThat(findings.get(0).problem()).contains("physical_collection_id").contains("no VALID id twin");
        assertThat(IdUniqueIndexPass.allValid(ctx())).as("and gate 3's census says the same, by SPECS").isFalse();
    }

    /** C1(2): the topics index has no twin by design; the reason is what holds the census green. */
    @Test
    void theTopicsReasonIsRequired_withoutItTheFullListIsRed() {
        assertThat(NonUniqueTwinCensus.EXEMPT).containsKey(TOPICS_NAME_INDEX);
        assertThat(NonUniqueTwinCensus.EXEMPT.get(TOPICS_NAME_INDEX)).contains("doc_count").contains("few");
        assertThat(NonUniqueTwinCensus.EXEMPT).as("the other reason: document_aspects' name index rests on its arbiter twin's prefix").containsKey(ASPECTS_NAME_INDEX);

        var findings = NonUniqueTwinCensus.unsupported(ctx(), NonUniqueTwinCensus.P41_FULL, Map.of());

        assertThat(names(findings)).as("the indexes that stand on a reason alone: aspects' on its arbiter twin's prefix, topics' on its few rows")
            .containsExactlyInAnyOrder(ASPECTS_NAME_INDEX, TOPICS_NAME_INDEX);
        var withoutTopics = new java.util.HashMap<>(NonUniqueTwinCensus.EXEMPT);
        withoutTopics.remove(TOPICS_NAME_INDEX);
        assertThat(names(NonUniqueTwinCensus.unsupported(ctx(), NonUniqueTwinCensus.P41_FULL, withoutTopics))).as("topics' entry removed alone").containsExactly(TOPICS_NAME_INDEX);
    }

    @Test
    void aSyntheticNameKeyedIndexWithNeitherATwinNorAReasonTurnsItRed_byKey_andByPredicate() throws Exception {
        createIndex(SYNTHETIC, "topic_assignments", null, "tenant_id", "source_collection", "doc_id");
        assertThat(names(NonUniqueTwinCensus.unsupported(ctx(), NonUniqueTwinCensus.P41_FULL))).as("named in its key").containsExactly(SYNTHETIC);
        assertThat(names(NonUniqueTwinCensus.unsupported(ctx(), STEP2))).as("topic_assignments is in step 2's list").containsExactly(SYNTHETIC);

        createIndex(SYNTHETIC + "_id", "topic_assignments", null, "tenant_id", "source_collection_id", "doc_id");
        assertThat(NonUniqueTwinCensus.unsupported(ctx(), NonUniqueTwinCensus.P41_FULL)).as("its id twin makes it green").isEmpty();

        withSearchPath(d -> d.dropIndex(DSL.name(SYNTHETIC)).execute());
        withSearchPath(d -> d.dropIndex(DSL.name(SYNTHETIC + "_id")).execute());
        createIndex(SYNTHETIC, "topic_assignments", column("source_collection").isNotNull(), "tenant_id", "assigned_by");
        assertThat(names(NonUniqueTwinCensus.unsupported(ctx(), NonUniqueTwinCensus.P41_FULL))).as("named only in its predicate").containsExactly(SYNTHETIC);
    }

    @Test
    void anIndexOfATableOutsideTheListIsNotLookedAt_soStep2sListLeavesCatalogDocumentsAndTopicsAlone() throws Exception {
        withSearchPath(d -> d.dropIndex(DSL.name(CATALOG_TWIN)).execute());
        createIndex(SYNTHETIC, "catalog_documents", null, "tenant_id", "physical_collection", "tumbler");

        assertThat(names(NonUniqueTwinCensus.unsupported(ctx(), NonUniqueTwinCensus.P41_FULL, Map.of())))
            .as("the full list sees the lost twin's name index, the synthetic one and the two reason-only indexes")
            .containsExactlyInAnyOrder(CATALOG_NAME_INDEX, SYNTHETIC, TOPICS_NAME_INDEX, ASPECTS_NAME_INDEX);
        assertThat(NonUniqueTwinCensus.unsupported(ctx(), STEP2, Map.of()))
            .as("step 2 drops none of catalog_documents', topics' or document_aspects' columns, so none of their indexes is its business").isEmpty();
        assertThat(NonUniqueTwinCensus.nameHolding(ctx(), STEP2)).as("non-vacuity: step 2's census reads the chunk family's indexes").contains("idx_ta_tenant_by_source", "idx_catalog_chunks_collection")
            .doesNotContain(CATALOG_NAME_INDEX, SYNTHETIC, TOPICS_NAME_INDEX, ASPECTS_NAME_INDEX);
        assertThat(NonUniqueTwinCensus.unsupported(ctx(), List.of())).as("an empty list asks nothing").isEmpty();
    }
}
