// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;

import com.fasterxml.jackson.databind.JsonNode;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import dev.nexus.service.db.CollectionIds;
import org.jooq.Condition;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.Record;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.Timeout;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.UUID;
import java.util.concurrent.TimeUnit;

/**
 * RDR-229 P4.1 restore-ids (nexus-p2m1x.35): a live collection and a tombstone of the SAME label, each with a child row in every table that holds a collection id
 * (the 15 NAME_ID tables of p31-checks.tsv that exist on the store, and the catalog document's {@code physical_collection_id}), export from the store step 5
 * leaves and restore. Each child row is asserted by its own marker on the new id of ITS registry row, never on the label's other row (a map built from the label
 * would put every child on one of the two). A file written after step 5 is refused, by name and writing nothing, by a store that has run steps 1 to 4 and not 5.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
@Timeout(value = 300, unit = TimeUnit.SECONDS)
class Rdr229P41Step4SharedLabelRestoreTest {

    private static final String BGE = "bge-base-en-v15-768";

    private ImportTestEnv post5;
    private ImportTestEnv post4;

    @BeforeAll
    void start() throws Exception {
        post5 = ImportTestEnv.startPostDrop(Shape.POST5);
        post4 = ImportTestEnv.startPostDrop(Shape.POST4);
    }

    @AfterAll
    void stop() {
        if (post5 != null) post5.close();
        if (post4 != null) post4.close();
    }

    /** A table with a collection-id column: the marker expression that names a row (null: one row per side, told apart by the id alone) and the id column. */
    private record Check(String table, Field<String> marker, String idColumn, Condition where) {
        Check(String table, Field<String> marker, String idColumn) {
            this(table, marker, idColumn, DSL.trueCondition());
        }
    }

    private static Field<String> text(String column) {
        return DSL.field(DSL.name(column), String.class);
    }

    /** {@code encode(<column>, 'hex')}, the form a bytea marker is told apart by. */
    private static Field<String> hexOf(String column) {
        return DSL.function("encode", String.class, DSL.field(DSL.name(column), byte[].class), DSL.inline("hex"));
    }

    private static final List<Check> CHECKS = List.of(
        new Check("catalog_documents", text("tumbler"), "physical_collection_id"),
        new Check("topics", text("label"), "collection_id"),
        new Check("taxonomy_meta", null, "collection_id"),
        new Check("taxonomy_centroids", text("label"), "collection_id"),
        new Check("document_aspects", text("source_uri"), "collection_id"),
        new Check("document_highlights", text("source_uri"), "collection_id"),
        new Check("chunks", hexOf("chash"), "collection_id", text("chunk_text").like("chunk %")),
        new Check("catalog_document_chunks", hexOf("chash"), "collection_id"),
        new Check("chunk_orphaned_at", hexOf("chash"), "collection_id"),
        new Check("topic_assignments", hexOf("doc_id"), "source_collection_id"));

    /**
     * The NAME_ID tables the restore never carries, because the registry excludes them ({@code TenantExport#excluded}): in-flight and operational state that
     * stays on its engine.
     */
    private static final List<String> NEVER_RESTORED = List.of("canary_query_ring", "chash_remap", "pdf_pipeline", "reembed_jobs");
    /** Absent on most installs and on the fixture (p31-checks.tsv's note), so no row of it to place. */
    private static final String ABSENT = "aspect_extraction_queue";

    /**
     * {@link BackupShapeChecks#shapeViolations} on POST4, which no other test calls it with (nexus-p2m1x.35 residual): post4 is clean on its own
     * predicate, and the predicates of its neighbours name exactly the column that tells them apart, the registry's {@code superseded_by}. A
     * predicate that kept its own copy of the shape's drop set could drift from the fixture's and pass POST2's set off as POST4's.
     */
    @Test
    void theShapeCheckOfPost4AgreesWithTheFixtureAndTellsItFromPost5() {
        String supersededBy = "catalog_collections.superseded_by";
        assertThat(violations(post4, Shape.POST4)).as("post4 on the post4 predicate").isEmpty();
        assertThat(violations(post4, Shape.POST5)).as("post4 keeps only superseded_by").containsExactly(supersededBy);
        assertThat(violations(post5, Shape.POST4)).as("post5 drops superseded_by, which post4 keeps").containsExactly(supersededBy);
        assertThat(violations(post4, Shape.POST2))
            .as("post4 drops the name columns outside the chunk family, which post2 keeps").isNotEmpty().doesNotContain(supersededBy);
    }

    private static List<String> violations(ImportTestEnv env, Shape shape) {
        return env.su(ctx -> BackupShapeChecks.shapeViolations(ctx, shape));
    }

    @Test
    void theCheckCoversEveryNameIdTableTheRestoreCarries() throws Exception {
        List<String> nameIdTables = new ArrayList<>();
        for (String[] r : Rdr229CompleteStamps.checkRows()) {
            if (r[4].equals("NAME_ID") && !nameIdTables.contains(r[0])) nameIdTables.add(r[0]);
        }
        assertThat(nameIdTables).as("non-vacuity: p31-checks.tsv's NAME_ID tables").hasSizeGreaterThanOrEqualTo(14);
        List<String> covered = new ArrayList<>(CHECKS.stream().map(Check::table).toList());
        covered.addAll(NEVER_RESTORED);
        covered.add(ABSENT);
        assertThat(covered).as("every NAME_ID table is checked here or is one the restore never carries").containsAll(nameIdTables);
        for (String table : NEVER_RESTORED) {
            assertThat(dev.nexus.service.db.TenantExport.exportable(table)).as("%s is not restored, so it has no child to place", table).isEmpty();
        }
        for (Check c : CHECKS) {
            assertThat(dev.nexus.service.db.TenantExport.exportable(c.table())).as("%s is restored", c.table()).isPresent();
        }
    }

    @Test
    void everyChildOfALiveCollectionAndATombstoneOfOneLabelRestoresOnItsOwnRegistryRow() throws Exception {
        String src = "t-p41-shared-src";
        String token = post5.newTenant(src);
        String label = TenantExportBatteryTest.Seed.collection(src, 768);
        Map<String, Long> srcIds = post5.su(ctx -> {
            PgContainerHelper.insertCollection(ctx, src, label, BGE);
            long live = CollectionIds.require(ctx, src, label);
            long tomb = Rdr229P41Step4RestoreIdsTest.cloneRegistryRowAsTombstone(ctx, src, live);
            seedSide(ctx, src, "live", live);
            seedSide(ctx, src, "tomb", tomb);
            return Map.of("live", live, "tomb", tomb);
        });
        for (Check c : CHECKS) {
            if (!exists(post5, c.table())) continue;
            long rows = post5.su(ctx -> (long) ctx.fetchCount(DSL.table(DSL.name("nexus", c.table())), col("tenant_id").eq(src).and(c.where())));
            assertThat(rows).as("non-vacuity: %s holds a row on each of the two registry rows", c.table()).isEqualTo(2L);
        }

        ImportTestEnv.BackupFile file = post5.export(token);
        String dst = "t-p41-shared-dst";
        JsonNode end = post5.restore(post5.newTenant(dst), file);
        assertThat(end.path("status").asText()).as(end.toString()).isEqualTo("committed");
        Map<String, Long> dstIds = post5.su(ctx -> {
            Map<String, Long> ids = new LinkedHashMap<>();
            for (Record r : ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID, CATALOG_COLLECTIONS.SUPERSEDED_BY_ID).from(CATALOG_COLLECTIONS)
                    .where(CATALOG_COLLECTIONS.TENANT_ID.eq(dst)).and(CATALOG_COLLECTIONS.NAME.eq(label)).fetch()) {
                ids.put(r.get(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID) == null ? "live" : "tomb", r.get(CATALOG_COLLECTIONS.COLLECTION_ID));
            }
            return ids;
        });
        assertThat(dstIds).containsOnlyKeys("live", "tomb");
        assertThat(dstIds.values()).as("a restore draws new ids").doesNotContainAnyElementsOf(srcIds.values());

        List<String> checked = new ArrayList<>();
        for (Check c : CHECKS) {
            if (!exists(post5, c.table())) continue;
            Map<String, Long> got = post5.su(ctx -> {
                Map<String, Long> m = new TreeMap<>();
                Field<String> key = c.marker() == null ? DSL.field(DSL.name("collection_id"), Long.class).cast(String.class) : c.marker();
                for (Record r : ctx.select(key.as("k"), DSL.field(DSL.name(c.idColumn()), Long.class).as("id")).from(DSL.table(DSL.name("nexus", c.table())))
                        .where(col("tenant_id").eq(dst)).and(c.where()).fetch()) {
                    m.put(r.get("k", String.class), r.get("id", Long.class));
                }
                return m;
            });
            if (c.marker() == null) {
                assertThat(got.values()).as("%s: one row on each restored registry row", c.table()).containsExactlyInAnyOrder(dstIds.get("live"), dstIds.get("tomb"));
            } else {
                assertThat(got).as("%s: each child on the new id of its own registry row", c.table())
                    .containsOnlyKeys(markerOf(c, "live"), markerOf(c, "tomb"))
                    .containsEntry(markerOf(c, "live"), dstIds.get("live")).containsEntry(markerOf(c, "tomb"), dstIds.get("tomb"));
            }
            checked.add(c.table());
        }
        assertThat(checked).as("non-vacuity: the tables of the check ").hasSize(CHECKS.size());
        Long successor = post5.su(ctx -> ctx.select(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(dst)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(dstIds.get("tomb"))).fetchOne().value1());
        assertThat(successor).as("the tombstone names the restored live row as its successor").isEqualTo(dstIds.get("live"));
    }

    @Test
    void aFileWrittenAfterStep5IsRefusedByNameByAStoreThatHasNotRunItAndNothingIsWritten() throws Exception {
        String src = "t-p41-s5file-src";
        String token = post5.newTenant(src);
        String label = TenantExportBatteryTest.Seed.collection(src, 768);
        post5.su(ctx -> {
            PgContainerHelper.insertCollection(ctx, src, label, BGE);
            long live = CollectionIds.require(ctx, src, label);
            long tomb = Rdr229P41Step4RestoreIdsTest.cloneRegistryRowAsTombstone(ctx, src, live);
            seedSide(ctx, src, "live", live);
            seedSide(ctx, src, "tomb", tomb);
            return null;
        });
        ImportTestEnv.BackupFile afterStep5 = post5.export(token);

        String dst = "t-p41-s5file-dst";
        var open = post4.open(post4.newTenant(dst), afterStep5);
        assertThat(open.statusCode()).as(open.body()).isEqualTo(422);
        assertThat(ImportTestEnv.json(open).get("reason").asText()).isEqualTo("file_not_loadable");
        assertThat(open.body()).as("the refusal names the registry and step 5").contains("catalog_collections has no superseded_by")
            .contains("written after P4.1 step 5");
        for (String table : List.of("catalog_collections", "topics", "chunks", "catalog_documents")) {
            long rows = post4.su(ctx -> (long) ctx.fetchCount(DSL.table(DSL.name("nexus", table)), col("tenant_id").eq(dst)));
            assertThat(rows).as("a refused restore leaves %s empty", table).isZero();
        }

        // the control: the store step 5 has not run on restores its own file (it carries superseded_by), so the refusal is the step-5 file's alone
        String own = "t-p41-s4file-src";
        String ownToken = post4.newTenant(own);
        String ownLabel = TenantExportBatteryTest.Seed.collection(own, 768);
        post4.su(ctx -> {
            PgContainerHelper.insertCollection(ctx, own, ownLabel, BGE);
            long id = CollectionIds.require(ctx, own, ownLabel);
            insert(ctx, "topics", List.of(col("tenant_id"), col("label"), col("collection_id"), col("created_at")), own, "own-topic", id, DSL.currentOffsetDateTime());
            return null;
        });
        ImportTestEnv.BackupFile beforeStep5 = post4.export(ownToken);
        String ownDst = "t-p41-s4file-dst";
        JsonNode end = post4.restore(post4.newTenant(ownDst), beforeStep5);
        assertThat(end.path("status").asText()).as(end.toString()).isEqualTo("committed");
        String restoredLabel = post4.su(ctx -> ctx.select(text("label")).from(DSL.table(DSL.name("nexus", "topics"))).where(col("tenant_id").eq(ownDst)).fetchOne().value1());
        assertThat(restoredLabel).isEqualTo("own-topic");
    }

    // -- the seeds ----------------------------------------------------------------------------------------------------------------

    private static String markerOf(Check c, String side) {
        return switch (c.table()) {
            case "catalog_documents" -> "1." + side + ".1";
            case "topics" -> side + "-topic";
            case "taxonomy_centroids" -> side + "-centroid";
            case "document_aspects", "document_highlights" -> "uri-" + side;
            case "chunks", "catalog_document_chunks" -> hex(digest("chunk-" + side));
            case "chunk_orphaned_at" -> hex(digest("orphan-" + side));
            case "topic_assignments" -> hex(digest("assigned-" + side));
            default -> throw new IllegalArgumentException(c.table());
        };
    }

    /** One child row per table for the registry row {@code collId}, each carrying its side's marker. */
    private static void seedSide(DSLContext ctx, String t, String side, long collId) {
        String doc = "1." + side + ".1";
        insert(ctx, "catalog_documents", List.of(col("tenant_id"), col("tumbler"), col("title"), col("physical_collection_id")), t, doc, "doc " + side, collId);
        insert(ctx, "topics", List.of(col("tenant_id"), col("label"), col("collection_id"), col("created_at")), t, side + "-topic", collId, DSL.currentOffsetDateTime());
        long topic = ctx.select(DSL.field(DSL.name("id"), Long.class)).from(DSL.table(DSL.name("nexus", "topics")))
            .where(col("tenant_id").eq(t)).and(text("label").eq(side + "-topic")).fetchOne().value1();
        insert(ctx, "taxonomy_meta", List.of(col("tenant_id"), col("collection_id")), t, collId);
        insert(ctx, "taxonomy_centroids", List.of(col("tenant_id"), col("collection_id"), col("topic_id"), col("label"), col("embedding_model"), VectorSeeds.centroidEmbedding(768)),
            t, collId, topic, side + "-centroid", BGE, DSL.val(TenantExportBatteryTest.Seed.vector(768, 3), VectorSeeds.centroidEmbedding(768)));
        insert(ctx, "document_aspects", List.of(col("tenant_id"), col("collection_id"), col("source_path"), col("extracted_at"), col("model_version"),
            col("extractor_name"), col("source_uri"), col("doc_id")), t, collId, "p-" + side, DSL.currentOffsetDateTime(), "m", "e", "uri-" + side, doc);
        insert(ctx, "document_highlights", List.of(col("tenant_id"), col("doc_id"), col("source_uri"), col("collection_id"), col("ingested_at")),
            t, doc, "uri-" + side, collId, DSL.currentOffsetDateTime());
        for (String kind : List.of("chunk", "orphan", "assigned")) {
            insert(ctx, "chunks", List.of(col("tenant_id"), col("collection_id"), col("chash"), col("embedding_model"), col("chunk_text"), VectorSeeds.chunkEmbedding(768)),
                t, collId, digest(kind + "-" + side), BGE, kind + " " + side, DSL.val(TenantExportBatteryTest.Seed.vector(768, 7), VectorSeeds.chunkEmbedding(768)));
        }
        insert(ctx, "catalog_document_chunks", List.of(col("tenant_id"), col("doc_id"), col("position"), col("chash"), col("chunk_index"), col("embedding_model"), col("collection_id")),
            t, doc, 0, digest("chunk-" + side), 0, BGE, collId);
        insert(ctx, "chunk_orphaned_at", List.of(col("tenant_id"), col("chash"), col("orphaned_at"), col("embedding_model"), col("collection_id")),
            t, digest("orphan-" + side), DSL.currentOffsetDateTime(), BGE, collId);
        insert(ctx, "topic_assignments", List.of(col("tenant_id"), col("doc_id"), col("topic_id"), col("embedding_model"), col("source_collection_id")),
            t, digest("assigned-" + side), topic, BGE, collId);
    }

    private static boolean exists(ImportTestEnv env, String table) {
        return env.su(ctx -> exists(ctx, table));
    }

    private static boolean exists(DSLContext ctx, String table) {
        return ctx.select(DSL.function("to_regclass", Object.class, DSL.val("nexus." + table))).fetchOne().value1() != null;
    }

    private static byte[] digest(String text) {
        try {
            return MessageDigest.getInstance("SHA-256").digest(text.getBytes(StandardCharsets.UTF_8));
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    private static String hex(byte[] bytes) {
        return HexFormat.of().formatHex(bytes);
    }

    private static Field<Object> col(String name) {
        return DSL.field(DSL.name(name));
    }

    /** One INSERT into {@code nexus.<table>}: a value that is a field goes in as it is, any other is bound by its Java type. */
    private static void insert(DSLContext ctx, String table, List<Field<?>> columns, Object... values) {
        ctx.insertInto(DSL.table(DSL.name("nexus", table)), columns)
            .values(java.util.Arrays.stream(values).<Field<?>>map(v -> v instanceof Field<?> f ? f : DSL.val(v)).toList()).execute();
    }
}
