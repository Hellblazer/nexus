// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static org.assertj.core.api.Assertions.assertThat;

import com.fasterxml.jackson.databind.JsonNode;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import org.jooq.Condition;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.function.UnaryOperator;

/**
 * RDR-229 P4.1 (P41-A6, nexus-p2m1x.35): tenant backups against the schema P4.1 leaves ("post5": no collection-name column, no
 * {@code superseded_by}, one live registry row per label). Two things a restore must do there that it did not need to before:
 * repoint a tombstone from the file's own {@code superseded_by} text (the target has no such column to read), and restore a file
 * written after P4.1, which carries ids only, with a tombstone that shares its label with a live row.
 *
 * <p>The post5 and post2 shapes are Phase 0's {@code Rdr229PostDropSchemaFixture} ({@link ImportTestEnv#startPostDrop}). An export can now be taken from
 * them (restore-ids, nexus-p2m1x.35: {@code TenantExport#keyedFor} keys the chunk family on the id, the registry declares its id key, and
 * {@code Rdr229P41Step4RestoreIdsTest} and {@code Rdr229P41Step4SharedLabelRestoreTest} round-trip such files), but the post-P4.1 file here is still made from a real
 * export of the pre-drop engine by removing the columns P4.1 drops, which is what such an engine writes; that keeps these tests on the file's shape rather than on
 * the export route.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41BackupTest {

    private ImportTestEnv pre;
    private ImportTestEnv post5;
    private ImportTestEnv post2;

    @BeforeAll
    void startAll() throws Exception {
        pre = ImportTestEnv.start();
        post5 = ImportTestEnv.startPostDrop(Shape.POST5);
        post2 = ImportTestEnv.startPostDrop(Shape.POST2);
    }

    @AfterAll
    void stopAll() {
        if (pre != null) pre.close();
        if (post5 != null) post5.close();
        if (post2 != null) post2.close();
    }

    /**
     * The post5 database is the shape the expand's own list says P4.1 leaves: every one of the 17 name columns and the registry's
     * {@code superseded_by} is gone. The check is {@link BackupShapeChecks#shapeViolations}, and it is not vacuous: the same predicate names
     * the columns that disagree on a store of another shape (post2 keeps the other thirteen name columns and {@code superseded_by}; the
     * unshaped store keeps all eighteen), so a wrong shape fails this test instead of passing it.
     */
    @Test
    void thePost5ShapeDropsEveryNameColumnOfTheExpandListAndTheCheckFailsOnAnyOtherShape() {
        assertThat(BackupShapeChecks.droppedNameColumns()).as("non-vacuity: the 17 name columns P4.1 drops").hasSize(17);
        assertThat(violations(post5, Shape.POST5)).as("post5 on the post5 predicate").isEmpty();
        assertThat(violations(post2, Shape.POST2)).as("post2 on the post2 predicate").isEmpty();

        assertThat(violations(post2, Shape.POST5))
            .as("post2 keeps the thirteen name columns outside the chunk family, and superseded_by (aspect_extraction_queue's is absent with its table on a store without it)")
            .hasSizeBetween(13, 14).contains("catalog_collections.superseded_by", "catalog_documents.physical_collection", "topics.collection")
            .doesNotContain("chunks.collection", "catalog_document_chunks.collection", "chunk_orphaned_at.collection", "topic_assignments.source_collection");
        assertThat(violations(pre, Shape.POST5)).as("an unshaped store on the post5 predicate").hasSizeBetween(17, 18);
        assertThat(violations(pre, Shape.POST2)).as("an unshaped store on the post2 predicate").hasSize(4).contains("chunks.collection");
    }

    private static List<String> violations(ImportTestEnv env, Shape shape) {
        return env.su(ctx -> BackupShapeChecks.shapeViolations(ctx, shape));
    }

    // ── file helpers ────────────────────────────────────────────────────────────────────────────

    private static ImportTestEnv.BackupFile fixture() throws Exception {
        try (var in = Rdr229P41BackupTest.class.getResourceAsStream(TenantImportFixtureTest.RESOURCE)) {
            assertThat(in).as("the committed fixture").isNotNull();
            return TenantBackupFiles.read(in.readAllBytes());
        }
    }

    private static ImportTestEnv.BackupFile editRows(ImportTestEnv.BackupFile file, String table,
                                                     UnaryOperator<List<BinaryCopyTestSupport.Row>> edit) {
        ImportTestEnv.BackupFile c = file.copy();
        c.pages.computeIfPresent(table, (k, pages) -> pages.stream().map(p -> {
            BinaryCopyTestSupport.Stream s = BinaryCopyTestSupport.parse(p);
            return BinaryCopyTestSupport.encode(new BinaryCopyTestSupport.Stream(s.header(), edit.apply(s.rows())));
        }).toList());
        return c.seal();
    }

    private static List<BinaryCopyTestSupport.Row> allRows(ImportTestEnv.BackupFile file, String table) {
        List<BinaryCopyTestSupport.Row> rows = new ArrayList<>();
        file.pages.getOrDefault(table, List.of()).forEach(p -> rows.addAll(BinaryCopyTestSupport.parse(p).rows()));
        return rows;
    }

    private static String text(BinaryCopyTestSupport.Row row, int index) {
        byte[] f = row.fields().get(index);
        return f == null ? null : new String(f, StandardCharsets.UTF_8);
    }

    private static Long bigint(BinaryCopyTestSupport.Row row, int index) {
        byte[] f = row.fields().get(index);
        return f == null ? null : ByteBuffer.wrap(f).getLong();
    }

    private static BinaryCopyTestSupport.Row with(BinaryCopyTestSupport.Row row, int index, byte[] value) {
        List<byte[]> f = new ArrayList<>(row.fields());
        f.set(index, value);
        return new BinaryCopyTestSupport.Row(f);
    }

    private static boolean has(ImportTestEnv.BackupFile file, String table, String column) {
        if (!file.tableNames().contains(table)) return false;
        for (JsonNode c : file.table(table).withArray("columns")) if (column.equals(c.get("name").asText())) return true;
        return false;
    }

    // ── a tombstone is repointed from the file's own successor name ─────────────────────────────

    /**
     * The pre-P3.1 fixture, with one registry row edited to name another as its successor and one to name a collection the file
     * does not hold, restored onto post5: the target has no {@code superseded_by} to read, so the restore reads the staged one. The
     * tombstone takes its successor's NEW id, a dangling one keeps its own, and a live row has no successor.
     */
    @Test
    void aTombstoneOfAnOldFileIsRepointedFromTheStagedSuccessorNameWhenTheTargetHasNoSuccessorColumn() throws Exception {
        ImportTestEnv.BackupFile file = fixture();
        int nameAt = file.columnIndex("catalog_collections", "name");
        int successorAt = file.columnIndex("catalog_collections", "superseded_by");
        List<BinaryCopyTestSupport.Row> registry = allRows(file, "catalog_collections");
        assertThat(registry.size()).as("the fixture's registry rows").isGreaterThanOrEqualTo(3);
        String tombstoned = text(registry.get(0), nameAt), successor = text(registry.get(1), nameAt), dangling = text(registry.get(2), nameAt);
        ImportTestEnv.BackupFile edited = editRows(file, "catalog_collections", rows -> rows.stream().map(r -> {
            String name = text(r, nameAt);
            if (name.equals(tombstoned)) return with(r, successorAt, successor.getBytes(StandardCharsets.UTF_8));
            if (name.equals(dangling)) return with(r, successorAt, "code__no-such-successor__voyage-code-3__v1".getBytes(StandardCharsets.UTF_8));
            return r;
        }).toList());

        String tenant = "t-p41-bk-tombstone";
        JsonNode end = post5.restore(post5.newTenant(tenant), edited);

        assertThat(end.get("status").asText()).as(end.toString()).isEqualTo("committed");
        Map<String, long[]> byName = post5.su(ctx -> {
            Map<String, long[]> out = new LinkedHashMap<>();
            ctx.select(DSL.field(DSL.name("name"), String.class), DSL.field(DSL.name("collection_id"), Long.class),
                    DSL.field(DSL.name("superseded_by_id"), Long.class))
                .from(DSL.table(DSL.name("nexus", "catalog_collections")))
                .where(DSL.field(DSL.name("tenant_id"), String.class).eq(tenant))
                .forEach(r -> out.put(r.value1(), new long[] {r.value2(), r.value3() == null ? -1 : r.value3()}));
            return out;
        });
        assertThat(byName).as("the restored registry").hasSize(registry.size());
        assertThat(byName.get(tombstoned)[1]).as("the tombstone points at its successor's NEW id").isEqualTo(byName.get(successor)[0]);
        assertThat(byName.get(tombstoned)[1]).isNotEqualTo(byName.get(tombstoned)[0]);
        assertThat(byName.get(dangling)[1]).as("a successor absent from the file leaves the row's own id").isEqualTo(byName.get(dangling)[0]);
        assertThat(byName.get(successor)[1]).as("a live row has no successor id").isEqualTo(-1L);
    }

    // ── a file written after P4.1: ids only, a tombstone sharing a live label ───────────────────

    /**
     * What a post-P4.1 engine writes: every collection-name column and {@code superseded_by} gone from the header and every row, a
     * tombstone and a live row of one label, the tombstone's children on the tombstone's id. Restored onto post5, every row lands on the
     * restored row of ITS collection (the live one or the tombstone, never the other that bears the same label) and the tombstone's
     * successor is the restored successor. Expected ids are computed from the file through the file's own ids, not read back from the load.
     */
    @Test
    void aBackupTakenAfterP41WithATombstoneSharingALiveLabelRestoresEveryRowOnItsOwnCollection() throws Exception {
        String src = "t-p41-bk-src";
        String token = pre.newTenant(src);
        List<String> failures = new ArrayList<>();
        pre.su(ctx -> {
            TenantExportBatteryTest.Seed.rows(ctx, src, 1, failures);
            return null;
        });
        assertThat(failures).as("the seed").isEmpty();
        ImportTestEnv.BackupFile file = pre.export(token);
        // the file as a post-P4.1 engine writes it: no name column of any table, no superseded_by
        file = withoutDroppedColumns(file);

        // one registry row becomes a tombstone that shares the label of another (and its content type, owner and model version; its embedding
        // model stays its own, see the class note), with the third as its successor
        String live = TenantExportBatteryTest.Seed.collection(src, 768);
        String tomb = TenantExportBatteryTest.Seed.collection(src, 384);
        String succ = TenantExportBatteryTest.Seed.collection(src, 1024);
        int nameAt = file.columnIndex("catalog_collections", "name");
        int idAt = file.columnIndex("catalog_collections", "collection_id");
        int successorAt = file.columnIndex("catalog_collections", "superseded_by_id");
        Map<String, Long> srcId = new LinkedHashMap<>();
        BinaryCopyTestSupport.Row liveSrcRow0 = null;
        for (var r : allRows(file, "catalog_collections")) {
            srcId.put(text(r, nameAt), bigint(r, idAt));
            if (text(r, nameAt).equals(live)) liveSrcRow0 = r;
        }
        assertThat(srcId).as("the seed's registry rows").containsKeys(live, tomb, succ);
        final BinaryCopyTestSupport.Row liveSrcRow = liveSrcRow0;
        long tombSrcId = srcId.get(tomb), liveSrcId = srcId.get(live), succSrcId = srcId.get(succ);
        final ImportTestEnv.BackupFile shared0 = file;
        ImportTestEnv.BackupFile shared1 = editRows(file, "catalog_collections", rows -> rows.stream().map(r -> {
            if (bigint(r, idAt) != tombSrcId) return r;
            BinaryCopyTestSupport.Row t = with(with(r, nameAt, live.getBytes(StandardCharsets.UTF_8)), successorAt,
                ByteBuffer.allocate(8).putLong(succSrcId).array());
            for (String column : TUPLE) {   // the live row's tuple but its model: the tombstone's children are of its own model's dimension
                if (column.equals("embedding_model")) continue;
                int at = shared0.columnIndex("catalog_collections", column);
                t = with(t, at, liveSrcRow.fields().get(at));
            }
            return t;
        }).toList());
        ImportTestEnv.BackupFile shared = shared1;

        String dst = "t-p41-bk-dst";
        JsonNode end = post5.restore(post5.newTenant(dst), shared);
        assertThat(end.get("status").asText()).as(end.toString()).isEqualTo("committed");

        // the restored registry: two rows bear the label, one is live; the tombstone's successor is the restored successor
        List<long[]> sharedRows = new ArrayList<>();   // {collection_id, superseded_by_id or -1}
        Map<String, Long> dstOfName = new LinkedHashMap<>();
        post5.su(ctx -> {
            ctx.select(DSL.field(DSL.name("name"), String.class), DSL.field(DSL.name("collection_id"), Long.class),
                    DSL.field(DSL.name("superseded_by_id"), Long.class))
                .from(DSL.table(DSL.name("nexus", "catalog_collections")))
                .where(DSL.field(DSL.name("tenant_id"), String.class).eq(dst)).forEach(r -> {
                    if (r.value1().equals(live)) sharedRows.add(new long[] {r.value2(), r.value3() == null ? -1 : r.value3()});
                    else dstOfName.put(r.value1(), r.value2());
                });
            return null;
        });
        assertThat(sharedRows).as("one tombstone and one live row bear the label").hasSize(2);
        long[] liveRow = sharedRows.stream().filter(r -> r[1] == -1).findFirst().orElseThrow();
        long[] tombRow = sharedRows.stream().filter(r -> r[1] != -1).findFirst().orElseThrow();
        assertThat(tombRow[1]).as("the tombstone's successor is the restored successor").isEqualTo(dstOfName.get(succ));
        // file id -> restored id, by (label, tombstone or not): the one pair that shares a label is told apart by its successor
        Map<Long, Long> toDst = new TreeMap<>();
        toDst.put(liveSrcId, liveRow[0]);
        toDst.put(tombSrcId, tombRow[0]);
        toDst.put(succSrcId, dstOfName.get(succ));

        long onTombstone = assertEveryIdColumnLandsOnItsOwnCollection(shared, dst, toDst, tombRow[0]);
        assertThat(onTombstone).as("non-vacuity: rows that sit on the tombstone and not on the live row of its label").isPositive();
    }

    /**
     * What a post-P4.1 engine writes when a tombstone and its live successor hold one whole tuple (tenant, content type, owner, model, model
     * version) and the tombstone keeps its children: {@code stagedLive} must tell the two apart by the file's {@code superseded_by_id}, the
     * only liveness column a post-P4.1 file has, else the live-tuple check calls them a conflicting pair and refuses. (The check pairs rows
     * of different names, {@code a.name < b.name}; a pair of one label is the case above, kept by the live-label index.) The tombstone is a
     * second collection of the live one's dimension, registered under another owner so the source engine accepts it, with the owner then
     * aligned in the file; its chunks stay in the file and land on its own restored row.
     */
    @Test
    void aBackupTakenAfterP41WithATombstoneAndItsLiveSuccessorOnOneTupleKeepsTheTombstonesChildren() throws Exception {
        String src = "t-p41-bk-tuple-src";
        String token = pre.newTenant(src);
        String live = TenantExportBatteryTest.Seed.collection(src, 768);
        String second = TenantExportBatteryTest.Seed.collection(src, 768, "b");
        List<String> failures = new ArrayList<>();
        pre.su(ctx -> {
            TenantExportBatteryTest.Seed.rows(ctx, src, 1, failures);
            TenantExportBatteryTest.Seed.collectionWithChunks(ctx, src, second, 3);
            return null;
        });
        assertThat(failures).as("the seed").isEmpty();
        ImportTestEnv.BackupFile file = withoutDroppedColumns(pre.export(token));

        int nameAt = file.columnIndex("catalog_collections", "name");
        int idAt = file.columnIndex("catalog_collections", "collection_id");
        int ownerAt = file.columnIndex("catalog_collections", "owner_id");
        int successorAt = file.columnIndex("catalog_collections", "superseded_by_id");
        Map<String, Long> srcId = new LinkedHashMap<>();
        BinaryCopyTestSupport.Row liveRow0 = null;
        for (var r : allRows(file, "catalog_collections")) {
            srcId.put(text(r, nameAt), bigint(r, idAt));
            if (text(r, nameAt).equals(live)) liveRow0 = r;
        }
        assertThat(srcId).as("the seed's registry rows").containsKeys(live, second);
        final BinaryCopyTestSupport.Row liveRow = liveRow0;
        long liveSrcId = srcId.get(live), tombSrcId = srcId.get(second);
        ImportTestEnv.BackupFile shared = editRows(file, "catalog_collections", rows -> rows.stream().map(r -> {
            if (bigint(r, idAt) != tombSrcId) return r;
            // the live row's owner (the rest of the tuple already agrees), and superseded by it
            return with(with(r, ownerAt, liveRow.fields().get(ownerAt)), successorAt, ByteBuffer.allocate(8).putLong(liveSrcId).array());
        }).toList());
        for (String column : TUPLE) {
            int at = shared.columnIndex("catalog_collections", column);
            assertThat(allRows(shared, "catalog_collections").stream().filter(r -> bigint(r, idAt) == liveSrcId || bigint(r, idAt) == tombSrcId)
                .map(r -> text(r, at)).distinct().count()).as("non-vacuity: the tombstone and the live row share %s", column).isEqualTo(1);
        }
        int chunkRefAt = shared.columnIndex("chunks", "collection_id");
        assertThat(allRows(shared, "chunks").stream().filter(r -> tombSrcId == bigint(r, chunkRefAt)).count())
            .as("non-vacuity: the tombstone's chunks are in the file").isEqualTo(3);

        String dst = "t-p41-bk-tuple-dst";
        JsonNode end = post5.restore(post5.newTenant(dst), shared);
        assertThat(end.get("status").asText()).as(end.toString()).isEqualTo("committed");

        Map<String, long[]> byName = post5.su(ctx -> {
            Map<String, long[]> out = new LinkedHashMap<>();
            ctx.select(DSL.field(DSL.name("name"), String.class), DSL.field(DSL.name("collection_id"), Long.class),
                    DSL.field(DSL.name("superseded_by_id"), Long.class))
                .from(DSL.table(DSL.name("nexus", "catalog_collections")))
                .where(DSL.field(DSL.name("tenant_id"), String.class).eq(dst))
                .forEach(r -> out.put(r.value1(), new long[] {r.value2(), r.value3() == null ? -1 : r.value3()}));
            return out;
        });
        assertThat(byName).containsKeys(live, second);
        assertThat(byName.get(second)[1]).as("the tombstone's successor is the restored live row").isEqualTo(byName.get(live)[0]);
        assertThat(byName.get(live)[1]).as("the live row has no successor").isEqualTo(-1L);
        Map<Long, Long> toDst = new TreeMap<>();
        for (var e : srcId.entrySet()) toDst.put(e.getValue(), byName.get(e.getKey())[0]);
        long onTombstone = assertEveryIdColumnLandsOnItsOwnCollection(shared, dst, toDst, byName.get(second)[0]);
        assertThat(onTombstone).as("non-vacuity: rows that sit on the tombstone and not on the live row of its tuple").isEqualTo(3);
    }

    // ── F1: a tombstone and its live successor share a tuple (the staged column, not the loaded one, says which is live) ───────────────

    /**
     * {@code stagedOrDefault} reads the column from the FILE'S stage, not from the columns the target loads. Post5 loads no
     * {@code superseded_by}, so reading the load plan would call every tombstone live and refuse a file whose tombstone and live
     * successor share a tuple (a model bump keeps the tuple and supersedes the old row). Restored onto post5, it commits, and both rows land.
     */
    @Test
    void anOldFileWhoseTombstoneAndLiveSuccessorShareATupleRestoresOntoPost5() throws Exception {
        ImportTestEnv.BackupFile file = fixture();
        int nameAt = file.columnIndex("catalog_collections", "name");
        int successorAt = file.columnIndex("catalog_collections", "superseded_by");
        List<BinaryCopyTestSupport.Row> registry = allRows(file, "catalog_collections");
        assertThat(registry.size()).isGreaterThanOrEqualTo(2);
        String tombstoned = text(registry.get(0), nameAt), successor = text(registry.get(1), nameAt);
        BinaryCopyTestSupport.Row live = registry.get(1);
        assertThat(text(live, successorAt)).as("non-vacuity: the successor is live in the file").isEmpty();
        ImportTestEnv.BackupFile tupleShared = editRows(file, "catalog_collections", rows -> rows.stream().map(r -> {
            if (!text(r, nameAt).equals(tombstoned)) return r;
            BinaryCopyTestSupport.Row t = with(r, successorAt, successor.getBytes(StandardCharsets.UTF_8));
            for (String column : TUPLE) {
                int at = file.columnIndex("catalog_collections", column);
                t = with(t, at, live.fields().get(at));
            }
            return t;
        }).toList());
        ImportTestEnv.BackupFile shared = withoutChildrenOf(tupleShared, tombstoned, null);
        for (String column : TUPLE) {
            int at = shared.columnIndex("catalog_collections", column);
            assertThat(allRows(shared, "catalog_collections").stream().filter(r -> text(r, nameAt).equals(tombstoned) || text(r, nameAt).equals(successor))
                .map(r -> text(r, at)).distinct().count()).as("non-vacuity: the two rows share %s", column).isEqualTo(1);
        }

        String tenant = "t-p41-bk-sharedtuple";
        JsonNode end = post5.restore(post5.newTenant(tenant), shared);

        assertThat(end.get("status").asText()).as(end.toString()).isEqualTo("committed");
        Map<String, long[]> byName = post5.su(ctx -> {
            Map<String, long[]> out = new LinkedHashMap<>();
            ctx.select(DSL.field(DSL.name("name"), String.class), DSL.field(DSL.name("collection_id"), Long.class),
                    DSL.field(DSL.name("superseded_by_id"), Long.class))
                .from(DSL.table(DSL.name("nexus", "catalog_collections")))
                .where(DSL.field(DSL.name("tenant_id"), String.class).eq(tenant))
                .forEach(r -> out.put(r.value1(), new long[] {r.value2(), r.value3() == null ? -1 : r.value3()}));
            return out;
        });
        assertThat(byName).as("both rows restored").containsKeys(tombstoned, successor);
        assertThat(byName.get(tombstoned)[1]).as("the tombstone points at its live successor of the same tuple").isEqualTo(byName.get(successor)[0]);
        assertThat(byName.get(successor)[1]).isEqualTo(-1L);
    }

    // ── qkj8a: the collection import's label filter does not reach a whole-tenant restore ──────────────

    /**
     * nexus-qkj8a: a NEW row of the collection import (ETL) labelled {@code retired_no_successor} is refused under {@code not_reserved}
     * ({@code CatalogRepository}'s import, through {@code CollectionLabel.importBreach}); the RDR says a whole-tenant restore is exempt. The
     * restore (TenantImportPlan, RestoreIdFill, TenantImportLoad) never calls {@code CollectionLabel}, so there is no filter to run before
     * or after the id fill: this pins the exemption against a later change that routes the restore's registry rows through the import's rule.
     * A post-P4.1 file whose live registry row carries the wire's no-successor word as its label restores onto post5, committed, the row
     * under that label with its own new id, and the children that name the row by id land on it.
     */
    @Test
    void aWholeTenantRestoreImportsARegistryRowLabelledRetiredNoSuccessorTheCollectionImportRefuses() throws Exception {
        String src = "t-p41-bk-reserved-src";
        String token = pre.newTenant(src);
        List<String> failures = new ArrayList<>();
        pre.su(ctx -> {
            TenantExportBatteryTest.Seed.rows(ctx, src, 1, failures);
            return null;
        });
        assertThat(failures).as("the seed").isEmpty();
        ImportTestEnv.BackupFile file = withoutDroppedColumns(pre.export(token));
        String reserved = "retired_no_successor";
        String live = TenantExportBatteryTest.Seed.collection(src, 768);
        int nameAt = file.columnIndex("catalog_collections", "name");
        int idAt = file.columnIndex("catalog_collections", "collection_id");
        Long liveSrcId = null;
        for (var r : allRows(file, "catalog_collections")) {
            if (text(r, nameAt).equals(live)) liveSrcId = bigint(r, idAt);
        }
        assertThat(liveSrcId).as("non-vacuity: the seed's 768-dimension collection is in the file").isNotNull();
        final long relabelledId = liveSrcId;
        ImportTestEnv.BackupFile edited = editRows(file, "catalog_collections", rows -> rows.stream()
            .map(r -> bigint(r, idAt) == relabelledId ? with(r, nameAt, reserved.getBytes(StandardCharsets.UTF_8)) : r).toList());
        int chunkRefAt = edited.columnIndex("chunks", "collection_id");
        long chunksOnIt = allRows(edited, "chunks").stream().filter(r -> relabelledId == bigint(r, chunkRefAt)).count();
        assertThat(chunksOnIt).as("non-vacuity: the file's chunks sit on the relabelled row").isPositive();

        String dst = "t-p41-bk-reserved-dst";
        JsonNode end = post5.restore(post5.newTenant(dst), edited);

        assertThat(end.get("status").asText()).as(end.toString()).isEqualTo("committed");
        Long restoredId = post5.su(ctx -> ctx.select(DSL.field(DSL.name("collection_id"), Long.class))
            .from(DSL.table(DSL.name("nexus", "catalog_collections")))
            .where(DSL.field(DSL.name("tenant_id"), String.class).eq(dst)).and(DSL.field(DSL.name("name"), String.class).eq(reserved))
            .fetchOne(DSL.field(DSL.name("collection_id"), Long.class)));
        assertThat(restoredId).as("the registry row labelled %s was restored, not refused", reserved).isNotNull();
        long landed = post5.su(ctx -> (long) ctx.fetchCount(DSL.table(DSL.name("nexus", "chunks")),
            DSL.field(DSL.name("tenant_id"), String.class).eq(dst).and(DSL.field(DSL.name("collection_id"), Long.class).eq(restoredId))));
        assertThat(landed).as("its chunks landed on it by id").isEqualTo(chunksOnIt);
    }

    // ── S5a: a P3.x file (names AND ids) restored onto post5 ────────────────────────────────────

    /**
     * What a P3.x engine writes: every name column AND every id column, the registry with both {@code superseded_by} and
     * {@code superseded_by_id}. Restored onto post5 the names are staged and dropped, the ids are the file's and are remapped: every row lands
     * on the restored row of its collection, and the tombstone's successor is the restored successor.
     */
    @Test
    void aP3xBackupWithNamesAndIdsRestoresOntoPost5EveryRowOnItsOwnCollection() throws Exception {
        String src = "t-p41-bk-p3x-src";
        String token = pre.newTenant(src);
        List<String> failures = new ArrayList<>();
        pre.su(ctx -> {
            TenantExportBatteryTest.Seed.rows(ctx, src, 1, failures);
            return null;
        });
        assertThat(failures).as("the seed").isEmpty();
        ImportTestEnv.BackupFile file = pre.export(token);
        assertThat(has(file, "catalog_collections", "superseded_by") && has(file, "catalog_collections", "superseded_by_id"))
            .as("non-vacuity: the file carries both the name and the id of the successor").isTrue();
        assertThat(has(file, "chunks", "collection") && has(file, "chunks", "collection_id")).as("and both on a data table").isTrue();
        int nameAt = file.columnIndex("catalog_collections", "name");
        int idAt = file.columnIndex("catalog_collections", "collection_id");
        int nameSucc = file.columnIndex("catalog_collections", "superseded_by");
        int idSucc = file.columnIndex("catalog_collections", "superseded_by_id");
        Map<String, Long> srcId = new LinkedHashMap<>();
        Map<Long, String> nameOfId = new TreeMap<>();
        for (var r : allRows(file, "catalog_collections")) {
            srcId.put(text(r, nameAt), bigint(r, idAt));
            nameOfId.put(bigint(r, idAt), text(r, nameAt));
        }
        String tomb = null, succ = null;
        for (var r : allRows(file, "catalog_collections")) {
            if (bigint(r, idSucc) == null) continue;
            tomb = text(r, nameAt);
            succ = nameOfId.get(bigint(r, idSucc));
            assertThat(succ).as("the file's successor id names a registry row of the file; its name is %s", text(r, nameSucc)).isEqualTo(text(r, nameSucc));
        }
        assertThat(tomb).as("non-vacuity: the seed's tombstone").isNotNull();

        String dst = "t-p41-bk-p3x-dst";
        JsonNode end = post5.restore(post5.newTenant(dst), file);
        assertThat(end.get("status").asText()).as(end.toString()).isEqualTo("committed");

        Map<String, long[]> byName = post5.su(ctx -> {
            Map<String, long[]> out = new LinkedHashMap<>();
            ctx.select(DSL.field(DSL.name("name"), String.class), DSL.field(DSL.name("collection_id"), Long.class),
                    DSL.field(DSL.name("superseded_by_id"), Long.class))
                .from(DSL.table(DSL.name("nexus", "catalog_collections")))
                .where(DSL.field(DSL.name("tenant_id"), String.class).eq(dst))
                .forEach(r -> out.put(r.value1(), new long[] {r.value2(), r.value3() == null ? -1 : r.value3()}));
            return out;
        });
        assertThat(byName.keySet()).as("the restored registry").isEqualTo(srcId.keySet());
        assertThat(byName.get(tomb)[1]).as("the tombstone's successor is the restored successor").isEqualTo(byName.get(succ)[0]);
        Map<Long, Long> toDst = new TreeMap<>();
        srcId.forEach((n, id) -> toDst.put(id, byName.get(n)[0]));
        assertEveryIdColumnLandsOnItsOwnCollection(file, dst, toDst, byName.get(tomb)[0]);
    }

    // ── a pre-P4.1 file onto post2: the eleven tables' W-B triggers survive step 2 and fire on the restore ──────────

    /**
     * Post2 keeps the eleven non-chunk tables' name columns and their vectors-090 {@code *_name_from_id} triggers (a real step 2 drops
     * only the chunk family's; step 4 drops these). A restore INSERTs into those tables, so those triggers fire on it. This restores a
     * pre-P4.1 file (names and ids) onto post2 and asserts it commits and that every restored row of three trigger-bearing tables
     * ({@code document_aspects}, {@code catalog_documents}, {@code topics}) has its registry row's name in its name column.
     *
     * <p>Who fills the name differs by table, and only one table makes the trigger the filler. For {@code document_aspects} and
     * {@code topics} the file's names are blank and {@code RestoreIdFill.fillIds} gives a mapped row its collection's current name before the load
     * (the trigger then fires, finds a name, and does nothing, so it is exercised for "does not fail", not for the fill). {@code catalog_documents}
     * is the one table of the three whose name column the plan lets a file lack (the others' are key or reference columns, refused as in the test
     * above): the file here omits {@code physical_collection}, the load takes the column's default {@code ''}, and the trigger is the only thing
     * that sets the name from {@code physical_collection_id}.
     */
    @Test
    void aPreP41FileRestoresOntoPost2WhereTheElevenTablesNameFromIdTriggersFireAndTheNameIsTheRegistrys() throws Exception {
        String src = "t-p41-bk-post2-src";
        String token = pre.newTenant(src);
        List<String> failures = new ArrayList<>();
        pre.su(ctx -> {
            TenantExportBatteryTest.Seed.rows(ctx, src, 1, failures);
            return null;
        });
        assertThat(failures).as("the seed").isEmpty();
        // table, name column, id column: three tables whose trigger fires on INSERT (document_aspects, catalog_documents, topics)
        List<String[]> triggered = List.of(new String[] {"document_aspects", "collection", "collection_id"},
            new String[] {"catalog_documents", "physical_collection", "physical_collection_id"},
            new String[] {"topics", "collection", "collection_id"});
        ImportTestEnv.BackupFile file = pre.export(token);
        Map<String, Long> fileRows = new LinkedHashMap<>();
        for (String[] t : triggered) {
            assertThat(has(file, t[0], t[1]) && has(file, t[0], t[2])).as("non-vacuity: the pre-P4.1 file carries %s.%s and %s", t[0], t[1], t[2]).isTrue();
            if (t[0].equals("catalog_documents")) {
                file = file.withoutColumn(t[0], t[1]);   // the trigger is the only thing that can set this name
                assertThat(has(file, t[0], t[1])).as("the file lacks %s.%s", t[0], t[1]).isFalse();
            } else {
                int nameAt = file.columnIndex(t[0], t[1]);
                file = editRows(file, t[0], rows -> rows.stream().map(r -> with(r, nameAt, new byte[0])).toList());
                assertThat(allRows(file, t[0]).stream().map(r -> text(r, nameAt)).distinct().toList()).as("the file's names are blank").containsExactly("");
            }
            fileRows.put(t[0], (long) allRows(file, t[0]).size());
            assertThat(fileRows.get(t[0])).as("non-vacuity: %s rows in the file", t[0]).isPositive();
        }
        for (String[] t : triggered) {
            long triggers = post2.su(ctx -> (long) ctx.fetchCount(DSL.table(DSL.name("pg_catalog", "pg_trigger")).as("g")
                .join(DSL.table(DSL.name("pg_catalog", "pg_proc")).as("p")).on(DSL.field(DSL.name("p", "oid")).eq(DSL.field(DSL.name("g", "tgfoid")))),
                DSL.field(DSL.name("p", "proname"), String.class).eq(t[0] + "_name_from_id")
                    .and(DSL.field(DSL.name("g", "tgisinternal"), Boolean.class).isFalse())));
            assertThat(triggers).as("non-vacuity: post2 carries the W-B trigger of %s", t[0]).isPositive();
        }

        String dst = "t-p41-bk-post2-dst";
        JsonNode end = post2.restore(post2.newTenant(dst), file);
        assertThat(end.get("status").asText()).as(end.toString()).isEqualTo("committed");

        for (String[] t : triggered) {
            long[] counts = post2.su(ctx -> {
                var row = DSL.table(DSL.name("nexus", t[0])).as("t");
                var reg = DSL.table(DSL.name("nexus", "catalog_collections")).as("r");
                Condition ofTenant = DSL.field(DSL.name("t", "tenant_id"), String.class).eq(dst);
                long total = ctx.fetchCount(row, ofTenant);
                long named = ctx.fetchCount(row.join(reg).on(DSL.field(DSL.name("r", "tenant_id"), String.class).eq(DSL.field(DSL.name("t", "tenant_id"), String.class))
                        .and(DSL.field(DSL.name("r", "collection_id"), Long.class).eq(DSL.field(DSL.name("t", t[2]), Long.class)))),
                    ofTenant.and(DSL.field(DSL.name("t", t[1]), String.class).eq(DSL.field(DSL.name("r", "name"), String.class)))
                        .and(DSL.field(DSL.name("t", t[1]), String.class).ne("")));
                return new long[] {total, named};
            });
            assertThat(counts[0]).as("%s: every row of the file restored", t[0]).isEqualTo(fileRows.get(t[0]));
            assertThat(counts[1]).as("%s: every restored row's %s is its registry row's name (not blank)", t[0], t[1]).isEqualTo(counts[0]);
        }
    }

    // ── S5b: a post-P4.1 file onto a store that still has the name columns is refused ──────────

    /**
     * A file written after P4.1 has no name column. A store before the drop (or after step 2 only) still has the NAME_ID CHECKs, which read
     * the name: a restore that wrote ids and no names would break them on every row, and a restore that invented names would write the
     * label of a collection that may share it. The restore refuses, leaving the tenant empty.
     */
    @Test
    void aPostP41FileOntoAStoreThatStillHasNameColumnsIsRefusedAndWritesNothing() throws Exception {
        String src = "t-p41-bk-refuse-src";
        String token = pre.newTenant(src);
        List<String> failures = new ArrayList<>();
        pre.su(ctx -> {
            TenantExportBatteryTest.Seed.rows(ctx, src, 1, failures);
            return null;
        });
        assertThat(failures).as("the seed").isEmpty();
        ImportTestEnv.BackupFile postDrop = withoutDroppedColumns(pre.export(token));
        for (var target : List.of(Map.entry("pre-drop", pre), Map.entry("post2", post2))) {
            String dst = "t-p41-bk-refuse-" + target.getKey();
            ImportTestEnv env = target.getValue();
            var open = env.open(env.newTenant(dst), postDrop);
            assertThat(open.statusCode()).as("%s: %s", target.getKey(), open.body()).isEqualTo(422);
            assertThat(ImportTestEnv.json(open).get("reason").asText()).isEqualTo("file_not_loadable");
            assertThat(open.body()).as("%s names the missing name column", target.getKey()).contains("is a key or reference column the file lacks");
            long rows = env.su(ctx -> ctx.fetchCount(DSL.table(DSL.name("nexus", "catalog_collections")),
                DSL.field(DSL.name("tenant_id"), String.class).eq(dst)));
            assertThat(rows).as("%s: a refused restore leaves the tenant empty", target.getKey()).isZero();
        }
    }

    /** The tuple columns the live-tuple check and D17 name: content type, owner, model, model version. */
    private static final List<String> TUPLE = List.of("content_type", "owner_id", "embedding_model", "model_version");

    /**
     * {@code file} without the rows of every table that name collection {@code tombName} / {@code tombId} (by the file's id when it has ids,
     * else by the name column). A tombstone that takes on its live successor's whole tuple takes its embedding model too, and a child's key
     * into the registry is {@code (tenant_id, collection_id, embedding_model)} on the shape P4.1 leaves (the stamped fixture enforces it; the
     * unstamped copy this test first ran on did not), with a per-model dimension check on the chunks, so a child cannot follow its collection
     * to another model. The tombstone here is an empty collection of the same model.
     */
    private static ImportTestEnv.BackupFile withoutChildrenOf(ImportTestEnv.BackupFile file, String tombName, Long tombId) {
        int removed = 0;
        java.util.Set<String> done = new java.util.HashSet<>();
        for (String[] tc : BackupShapeChecks.droppedNameColumns()) {
            String table = tc[0];
            if (!file.tableNames().contains(table) || !done.add(table)) continue;
            boolean byId = tombId != null && has(file, table, tc[2]);
            if (!byId && !has(file, table, tc[1])) continue;
            int refAt = file.columnIndex(table, byId ? tc[2] : tc[1]);
            int before = allRows(file, table).size();
            file = editRows(file, table, rows -> rows.stream()
                .filter(r -> !(byId ? tombId.equals(bigint(r, refAt)) : tombName.equals(text(r, refAt)))).toList());
            removed += before - allRows(file, table).size();
        }
        assertThat(removed).as("non-vacuity: child rows of the tombstone taken out of the file").isPositive();
        return file;
    }

    /** {@code file} without the 17 name columns and {@code superseded_by}: what a post-P4.1 engine writes. */
    private static ImportTestEnv.BackupFile withoutDroppedColumns(ImportTestEnv.BackupFile file) {
        int removed = 0;
        for (String[] tc : BackupShapeChecks.droppedNameColumns()) {
            if (has(file, tc[0], tc[1])) {
                file = file.withoutColumn(tc[0], tc[1]);
                removed++;
            }
        }
        if (has(file, "catalog_collections", "superseded_by")) {
            file = file.withoutColumn("catalog_collections", "superseded_by");
            removed++;
        }
        assertThat(removed).as("non-vacuity: name columns the file lost").isGreaterThan(10);
        return file;
    }

    /**
     * For every dropped name column's id column the file holds: the restored rows of {@code dst} count per collection id exactly as the file's
     * rows do once each file id is mapped through {@code toDst} (computed from the file, not read back from the load). Returns how many
     * rows (summed over the columns) sit on {@code onCollection}.
     */
    private long assertEveryIdColumnLandsOnItsOwnCollection(ImportTestEnv.BackupFile file, String dst, Map<Long, Long> toDst, long onCollection) {
        int examined = 0;
        long on = 0;
        for (String[] tc : BackupShapeChecks.droppedNameColumns()) {
            if (!has(file, tc[0], tc[2])) continue;
            int at = file.columnIndex(tc[0], tc[2]);
            Map<Long, Long> expected = new TreeMap<>(java.util.Comparator.nullsFirst(Long::compare));
            for (var r : allRows(file, tc[0])) {
                Long id = bigint(r, at);
                Long mapped = id == null ? null : toDst.get(id);
                if (id != null && mapped == null) throw new AssertionError(tc[0] + "." + tc[2] + " holds id " + id + ", a collection the registry of the file lacks");
                expected.merge(mapped, 1L, Long::sum);
            }
            Map<Long, Long> actual = post5.su(ctx -> BackupShapeChecks.actualIdCounts(ctx, dst, tc[0], tc[2]));
            assertThat(actual).as(tc[0] + "." + tc[2] + " on the restored ids").isEqualTo(expected);
            on += expected.getOrDefault(onCollection, 0L);
            examined++;
        }
        assertThat(examined).as("non-vacuity: id columns compared").isGreaterThan(5);
        return on;
    }
}
