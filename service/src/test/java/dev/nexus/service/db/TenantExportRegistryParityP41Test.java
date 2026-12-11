// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.db.TenantExportRegistryParityTest.copy;
import static dev.nexus.service.db.TenantExportRegistryParityChecks.p41Twins;
import static dev.nexus.service.db.TenantExportRegistryParityTest.primaryKeyMismatches;
import static dev.nexus.service.db.TenantExportRegistryParityTest.replacing;
import static dev.nexus.service.db.TenantExportRegistryParityChecks.retiredButStillLive;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.datamove.BootedSchema;
import dev.nexus.service.datamove.P41RealDrop;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture;
import dev.nexus.service.db.TenantExport.Column;
import dev.nexus.service.db.TenantExport.ExportTable;
import dev.nexus.service.db.TenantExportRegistryParityTest.LiveColumn;
import dev.nexus.service.db.TenantExportRegistryParityTest.LiveTable;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.TreeSet;

/**
 * RDR-229 P4.1 (P41-A6, nexus-p2m1x.35): the export registry's parity with the schema P4.1 leaves, split from
 * {@link TenantExportRegistryParityTest} (the test-file line cap). The retired list names every column P4.1 drops; a table keyed by a
 * UNIQUE constraint rather than a primary key (chunks after the drop, Q1) is judged by it.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class TenantExportRegistryParityP41Test {

    PostgreSQLContainer<?> pg;
    Map<String, LiveTable> live;

    @BeforeAll
    void migrateAndRead() throws Exception {
        pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            BootedSchema.migrateAndBoot(su);
        }
        try (Connection su = pg.createConnection("")) {
            live = TenantExportRegistryParityTest.readLiveRlsTables(DSL.using(su, SQLDialect.POSTGRES));
        }
    }

    @AfterAll
    void stop() {
        if (pg != null) pg.stop();
    }

    private static final Set<String> CHUNK_FAMILY_NAME_COLUMNS = Set.of("chunks.collection", "catalog_document_chunks.collection",
        "chunk_orphaned_at.collection", "topic_assignments.source_collection");

    @Test
    void theRetiredListHoldsEveryColumnP41DropsAndTheChunkFamilyOnesNameTheDropMoveForTheirChangeset() {
        Map<String, String> p41 = p41Twins();
        Set<String> retired = new TreeSet<>();
        TenantExport.RETIRED.stream().filter(TenantExport::retiredByP41).forEach(r -> retired.add(r.table() + "." + r.column()));
        assertThat(retired).as("the columns P4.1 drops: p31-checks.tsv's NAME_ID rows and superseded_by").isEqualTo(p41.keySet());
        assertThat(p41).as("non-vacuity: 17 name columns and the registry's successor name").hasSize(18);
        for (TenantExport.Retired r : TenantExport.RETIRED) {
            if (!TenantExport.retiredByP41(r)) continue;
            String key = r.table() + "." + r.column();
            if (CHUNK_FAMILY_NAME_COLUMNS.contains(key)) {
                assertThat(r.changeset()).as(key + " is dropped by the drop move, not by a changeset")
                    .isEqualTo(TenantExport.P41_DROP_CHANGESET);
            } else {
                assertThat(r.changeset()).as(key + " is dropped by a changeset, not by the drop move").doesNotStartWith("engine:");
            }
        }
        assertThat(TenantExport.RETIRED.stream().filter(r -> CHUNK_FAMILY_NAME_COLUMNS.contains(r.table() + "." + r.column())).count())
            .as("the four chunk-family columns").isEqualTo(4);
    }

    /** The tables whose name column a step-4 changeset ({@code rdr229-p41-step4-<table>}) drops, from the retired list. */
    static Set<String> step4Tables() {
        Set<String> out = new TreeSet<>();
        TenantExport.RETIRED.stream().filter(r -> r.changeset().startsWith(TenantExport.P41_TABLE_CHANGESET_PREFIX)).forEach(r -> out.add(r.table()));
        return out;
    }

    /**
     * The live {@code triggers} of {@code table} as its entry declares them, once step 4 may have applied (nexus-p2m1x.35, final-commit list e): the W-B name-fill
     * trigger of a step-4 table is live until the changeset applies and gone after, so no entry declares it and the live one is not counted; and
     * {@code catalog_documents_owner_to_collection} fires {@code UPDATE OF physical_collection_id} where vectors-078-4 (P3.5b form A, which the step-4 changeset's
     * RESTRICT drop needs applied first) rewrote it from {@code UPDATE OF physical_collection}, the text the entry declares.
     */
    static Map<String, String> withoutStep4NameFillTrigger(String table, Map<String, String> triggers) {
        if (!step4Tables().contains(table)) return triggers;
        Map<String, String> out = new TreeMap<>(triggers);
        out.remove("trg_" + table + "_name_from_id");
        out.computeIfPresent("catalog_documents_owner_to_collection", (k, v) -> v.replace("UPDATE OF physical_collection_id,", "UPDATE OF physical_collection,"));
        return out;
    }

    @Test
    void noEntryDeclaresTheNameFillTriggerOfATableStep4DropsAndTheLiveOneIsTheChangesetsToRemove() {
        assertThat(step4Tables()).as("non-vacuity: the retired list names the tables of the eleven step-4 changesets (the queue's among them)")
            .hasSize(11).contains("topics", "chash_remap", "aspect_extraction_queue");
        for (ExportTable e : TenantExport.TABLES) {
            if (!step4Tables().contains(e.name())) continue;
            assertThat(e.triggers().keySet()).as("%s: its W-B trigger is dropped with the name column (step 4), so it is not declared", e.name())
                .doesNotContain("trg_" + e.name() + "_name_from_id");
        }
        // before the changesets apply the live store still has the triggers: the comparison does not count them; a different live trigger is still one
        long live = 0;
        for (var t : this.live.values()) {
            if (step4Tables().contains(t.name()) && t.triggers().containsKey("trg_" + t.name() + "_name_from_id")) live++;
        }
        assertThat(live).as("non-vacuity: the booted store still carries the W-B triggers of the step-4 tables").isGreaterThanOrEqualTo(9);
        assertThat(TenantExportRegistryParityTest.triggerMismatches(this.live, TenantExport.TABLES)).isEmpty();
        Map<String, LiveTable> planted = new TreeMap<>(this.live);
        LiveTable topics = this.live.get("topics");
        Map<String, String> extra = new TreeMap<>(topics.triggers());
        extra.put("trg_topics_other", "BEFORE INSERT FOR EACH ROW");
        planted.put("topics", new LiveTable("topics", topics.columns(), topics.primaryKey(), topics.foreignKeys(), extra, topics.uniqueKeys()));
        assertThat(TenantExportRegistryParityTest.triggerMismatches(planted, TenantExport.TABLES)).singleElement().asString().startsWith("topics:");
        // vectors-078-4's rewrite of the owner trigger to the id column is the same trigger as the entry's; another column is not
        LiveTable docs = this.live.get("catalog_documents");
        Map<String, String> rewritten = new TreeMap<>(docs.triggers());
        String declaredFiring = rewritten.get("catalog_documents_owner_to_collection");
        assertThat(declaredFiring).as("non-vacuity: the booted store has the owner trigger").contains("UPDATE OF physical_collection,");
        rewritten.put("catalog_documents_owner_to_collection", declaredFiring.replace("physical_collection,", "physical_collection_id,"));
        Map<String, LiveTable> afterForm = new TreeMap<>(this.live);
        afterForm.put("catalog_documents", new LiveTable("catalog_documents", docs.columns(), docs.primaryKey(), docs.foreignKeys(), rewritten, docs.uniqueKeys()));
        assertThat(TenantExportRegistryParityTest.triggerMismatches(afterForm, TenantExport.TABLES)).as("the id form is the declared trigger").isEmpty();
        rewritten.put("catalog_documents_owner_to_collection", declaredFiring.replace("physical_collection,", "deleted_at,"));
        assertThat(TenantExportRegistryParityTest.triggerMismatches(afterForm, TenantExport.TABLES)).singleElement().asString().startsWith("catalog_documents:");
    }

    @Test
    void aColumnP41DropsMayBeLiveWhileItsIdTwinIsThereAndANonP41EntryMayNot() {
        // before the drop: every P4.1 entry names a live column, and the check passes (the booted schema is before the drop)
        assertThat(live.get("chunks").columns()).as("the booted schema still has the name column").containsKey("collection");
        assertThat(retiredButStillLive(live, TenantExport.RETIRED)).isEmpty();
        // the exemption is the P4.1 entries' alone: the same live column under any other changeset fails
        assertThat(retiredButStillLive(live, List.of(new TenantExport.Retired("chunks", "collection", "chunks-099"))))
            .containsExactly("chunks.collection: retired by chunks-099 and still a live column");
        // and a P4.1 entry for a live column that has no id twin fails: the exemption needs the thing that makes the drop safe
        Map<String, LiveTable> noTwin = new TreeMap<>(live);
        LiveTable chunks = live.get("chunks");
        Map<String, LiveColumn> cols = new LinkedHashMap<>(chunks.columns());
        cols.remove("collection_id");
        noTwin.put("chunks", new LiveTable("chunks", cols, chunks.primaryKey(), chunks.foreignKeys(), chunks.triggers(), chunks.uniqueKeys()));
        assertThat(retiredButStillLive(noTwin, TenantExport.RETIRED.stream().filter(r -> r.table().equals("chunks")).toList()))
            .singleElement().asString()
            .startsWith("chunks.collection: retired by " + TenantExport.P41_DROP_CHANGESET + " and still a live column");
        // after the drop the entries name nothing live, and the check passes on the shape P4.1 leaves (every dropped column removed)
        Map<String, LiveTable> post = new TreeMap<>(live);
        p41Twins().keySet().forEach(k -> {
            String table = k.substring(0, k.indexOf('.')), column = k.substring(k.indexOf('.') + 1);
            LiveTable t = post.get(table);
            if (t == null) return;
            Map<String, LiveColumn> remaining = new LinkedHashMap<>(t.columns());
            remaining.remove(column);
            post.put(table, new LiveTable(table, remaining, t.primaryKey(), t.foreignKeys(), t.triggers(), t.uniqueKeys()));
        });
        assertThat(post.get("chunks").columns()).doesNotContainKey("collection");
        assertThat(retiredButStillLive(post, TenantExport.RETIRED)).isEmpty();
    }

    @Test
    void theLiveReaderReadsTheUniqueKeysOfATableAndChunksIdKeyIsOneOfThem() {
        assertThat(live.get("chunks").uniqueKeys()).as("chunks' id UNIQUE, the key P4.1 leaves it with")
            .contains(List.of("tenant_id", "collection_id", "chash", "embedding_model"));
        assertThat(live.values().stream().mapToLong(t -> t.uniqueKeys().size()).sum()).as("unique keys read").isGreaterThan(5);
    }

    @Test
    void aTableWithNoPrimaryKeyIsKeyedByAUniqueKeyItsEntryDeclaresAndByNothingElse() {
        // chunks after P4.1 (Q1): no primary key, the id UNIQUE is the key
        List<String> idKey = List.of("tenant_id", "collection_id", "chash", "embedding_model");
        LiveTable chunks = live.get("chunks");
        Map<String, LiveTable> post = new TreeMap<>(live);
        // every key column guaranteed (the nullability half of Q1's wording has its own test below)
        Map<String, LiveColumn> guaranteed = new LinkedHashMap<>(chunks.columns());
        guaranteed.replaceAll((n, c) -> c.withNotNullGuaranteed(true));
        post.put("chunks", new LiveTable("chunks", guaranteed, List.of(), chunks.foreignKeys(), chunks.triggers(), List.of(idKey)));
        List<ExportTable> declared = replacing("chunks", t -> copy(t,
            List.of(new Column("tenant_id", "text"), new Column("collection_id", "bigint"), new Column("chash", "bytea"),
                new Column("embedding_model", "text")),
            t.reassignedId(), t.references(), t.triggers(), t.triggerMaintained(), t.notReferences()));
        assertThat(primaryKeyMismatches(post, declared)).as("the declared key is the live UNIQUE").isEmpty();
        // an entry that still declares the name key is wrong against that shape
        assertThat(primaryKeyMismatches(post, TenantExport.TABLES)).singleElement().asString().startsWith("chunks: live has no primary key");
        // a table with neither a primary key nor a unique key matching the entry is wrong
        post.put("chunks", new LiveTable("chunks", chunks.columns(), List.of(), chunks.foreignKeys(), chunks.triggers(), List.of()));
        assertThat(primaryKeyMismatches(post, declared)).singleElement().asString().startsWith("chunks: live has no primary key");
        // the shape with a primary key is judged by it, as before
        assertThat(primaryKeyMismatches(live, TenantExport.TABLES)).isEmpty();
    }

    /**
     * P41-C: on the store the drop move's REAL {@code on_complete} leaves, every entry keys on the key the live table has: the chunk family's
     * name key is gone with its column, and {@link TenantExport#keyedFor} reads the id key in its place ({@code chunks}: the id UNIQUE with every
     * column guaranteed, no primary key; {@code chunk_orphaned_at}: the primary key the move adds). The booted schema (before the drop) is judged
     * by the name key, as it always was, except that the registry is read on its declared id key there too (RDR-229 Q5). This store has not run step 5, so the registry's primary
     * key is still the name and the tables read on a live UNIQUE are pinned: the registry and {@code chunks}.
     */
    @Test
    void onTheStoreTheRealDropMoveLeavesTheChunkFamilyKeysOnItsIdColumnsAndEveryEntryIsKeyedOnItsLivePrimaryKeyOrIdUnique() throws Exception {
        PostgreSQLContainer<?> dropped = BootedSchema.startContainer();
        try (Connection su = dropped.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
            P41RealDrop.apply(su);
            Map<String, LiveTable> post = TenantExportRegistryParityTest.readLiveRlsTables(DSL.using(su, SQLDialect.POSTGRES));
            assertThat(post.get("chunks").columns()).as("non-vacuity: the name column went with the move").doesNotContainKey("collection");
            assertThat(post.get("chunks").primaryKey()).as("chunks has no primary key after the move (Q1)").isEmpty();
            assertThat(post.get("chunk_orphaned_at").primaryKey()).as("the move adds chunk_orphaned_at's id primary key")
                .containsExactly("tenant_id", "collection_id", "chash");
            Map<String, List<String>> keyed = new TreeMap<>();
            for (ExportTable t : TenantExport.TABLES) {
                LiveTable live = post.get(t.name());
                if (live == null) continue;
                keyed.put(t.name(), TenantExport.keyedFor(t, live.columns().keySet()).primaryKey().stream().map(Column::name).toList());
            }
            assertThat(keyed.get("chunks")).containsExactly("tenant_id", "collection_id", "chash", "embedding_model");
            assertThat(keyed.get("chunk_orphaned_at")).containsExactly("tenant_id", "collection_id", "chash");
            assertThat(keyed.get("catalog_document_chunks")).as("the manifest's key never named the collection")
                .containsExactly("tenant_id", "doc_id", "position");
            assertThat(primaryKeyMismatches(post, TenantExport.TABLES)).as("every entry's effective key is the live one").isEmpty();
            assertThat(TenantExportRegistryParityTest.uniqueStandIns(post, TenantExport.TABLES)).as("the tables read on a live UNIQUE, not the primary key").containsOnlyKeys("catalog_collections", "chunks");
            // the declared (name) key on its own names a column this shape does not have: the keyed read is what makes it right
            assertThat(TenantExport.exportable("chunks").orElseThrow().primaryKey()).extracting(Column::name)
                .anySatisfy(n -> assertThat(post.get("chunks").columns()).as("declared key column %s", n).doesNotContainKey(n));
        } finally {
            dropped.stop();
        }
    }

    private static final List<String> ID_KEY = List.of("tenant_id", "collection_id", "chash", "embedding_model");

    private static List<ExportTable> chunksKeyedById() {
        return replacing("chunks", t -> copy(t,
            List.of(new Column("tenant_id", "text"), new Column("collection_id", "bigint"), new Column("chash", "bytea"),
                new Column("embedding_model", "text")),
            t.reassignedId(), t.references(), t.triggers(), t.triggerMaintained(), t.notReferences()));
    }

    private Map<String, LiveTable> chunksWithUniqueAndNoPk(Map<String, LiveColumn> columns) {
        LiveTable chunks = live.get("chunks");
        Map<String, LiveTable> post = new TreeMap<>(live);
        post.put("chunks", new LiveTable("chunks", columns, List.of(), chunks.foreignKeys(), chunks.triggers(), List.of(ID_KEY)));
        return post;
    }

    /** F2 of the A6/A7 review, Q1's wording: a UNIQUE key stands in for the primary key only where each column is NOT NULL or covered. */
    @Test
    void aUniqueKeyStandsInForThePrimaryKeyOnlyWhereEachColumnIsNotNullOrCoveredByAValidatedIsNotNullCheck() {
        Map<String, LiveColumn> cols = new LinkedHashMap<>(live.get("chunks").columns());
        cols.replaceAll((n, c) -> c.withNotNullGuaranteed(true));
        assertThat(primaryKeyMismatches(chunksWithUniqueAndNoPk(cols), chunksKeyedById())).as("every key column guaranteed").isEmpty();
        for (String column : ID_KEY) {
            Map<String, LiveColumn> one = new LinkedHashMap<>(cols);
            one.put(column, cols.get(column).withNotNullGuaranteed(false));
            assertThat(primaryKeyMismatches(chunksWithUniqueAndNoPk(one), chunksKeyedById()))
                .as("%s may be NULL", column).singleElement().asString()
                .startsWith("chunks: the unique key").contains("[" + column + "] may be NULL");
        }
    }

    @Test
    void theLiveReaderMarksAColumnGuaranteedByNotNullOrByAValidatedCheckAndByNothingElse() throws Exception {
        Map<String, LiveColumn> chunks = live.get("chunks").columns();
        assertThat(chunks.get("tenant_id").notNullGuaranteed()).as("NOT NULL").isTrue();
        assertThat(chunks.get("chash").notNullGuaranteed()).as("NOT NULL").isTrue();
        assertThat(live.get("catalog_collections").columns().get("superseded_by_id").notNullGuaranteed())
            .as("a nullable column with no IS NOT NULL check").isFalse();
        assertThat(chunks.get("collection_id").notNullGuaranteed()).as("chunks.collection_id: held by a validated IS NOT NULL check in the booted schema").isTrue();
        assertThat(live.get("topics").columns().get("collection_id").notNullGuaranteed()).as("topics.collection_id is nullable here").isFalse();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.runSuperuserTestChangelog(su, "db/changelog-test/db.changelog-test-p41-notnull-check.xml",
                "databasechangelog_test_p41_notnull", Map.of());
            Map<String, LiveTable> notValid = TenantExportRegistryParityTest.readLiveRlsTables(DSL.using(su, SQLDialect.POSTGRES));
            assertThat(notValid.get("topics").columns().get("collection_id").notNullGuaranteed()).as("a NOT VALID IS NOT NULL check guarantees nothing").isFalse();
            PgContainerHelper.runSuperuserTestChangelog(su, "db/changelog-test/db.changelog-test-p41-notnull-validate.xml",
                "databasechangelog_test_p41_notnull_validate", Map.of());
            Map<String, LiveTable> valid = TenantExportRegistryParityTest.readLiveRlsTables(DSL.using(su, SQLDialect.POSTGRES));
            assertThat(valid.get("topics").columns().get("collection_id").notNullGuaranteed()).as("the same check validated does").isTrue();
        }
    }

    /** A keyless table declared keyless was never a mismatch: the UNIQUE rule must not newly flag one. */
    @Test
    void aKeylessTableWhoseEntryDeclaresNoKeyIsNotFlaggedByTheUniqueKeyRule() {
        LiveTable chunks = live.get("chunks");
        Map<String, LiveTable> post = new TreeMap<>(live);
        post.put("chunks", new LiveTable("chunks", chunks.columns(), List.of(), chunks.foreignKeys(), chunks.triggers(), List.of()));
        List<ExportTable> keyless = replacing("chunks", t -> copy(t, List.of(), t.reassignedId(), t.references(), t.triggers(),
            t.triggerMaintained(), t.notReferences()));
        assertThat(primaryKeyMismatches(post, keyless)).isEmpty();
        // and in the booted schema no RLS table is keyless with an entry the rule would reject
        assertThat(live.values().stream().filter(t -> t.primaryKey().isEmpty()).map(LiveTable::name).toList())
            .as("the RLS tables with no primary key in the booted schema").allSatisfy(n ->
                assertThat(primaryKeyMismatches(live, TenantExport.TABLES)).noneMatch(m -> m.startsWith(n + ":")));
    }
}
