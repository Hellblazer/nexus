// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static org.assertj.core.api.Assertions.assertThat;

import com.fasterxml.jackson.databind.JsonNode;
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
 * <p>The post5 shape is made by {@link Post5ShapeForBackups} (TODO(P41-A6): the Phase 0 {@code Rdr229PostDropSchemaFixture}). An export
 * cannot be taken from it yet: the registry's declared keys (and the keys of the tables that lose their name key) still name the dropped columns until
 * Phases C, E and F flip them (T2 nexus/rdr229-p41-plan-2026-12-05, K3), so the post-P4.1 file here is made from a real export of today's engine by
 * removing the columns P4.1 drops, which is what such an engine writes.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41BackupTest {

    private ImportTestEnv pre;
    private ImportTestEnv post5;

    @BeforeAll
    void startAll() throws Exception {
        pre = ImportTestEnv.start();
        post5 = ImportTestEnv.start();
        Post5ShapeForBackups.apply(post5);
    }

    @AfterAll
    void stopAll() {
        if (pre != null) pre.close();
        if (post5 != null) post5.close();
    }

    /** The fixture is the shape the expand's own list says P4.1 leaves: its changelog drops exactly the list's name columns, and each is gone. */
    @Test
    void thePost5ChangelogDropsExactlyTheNameColumnsOfTheExpandList() throws Exception {
        String xml = new String(Rdr229P41BackupTest.class.getResourceAsStream("/" + Post5ShapeForBackups.CHANGELOG).readAllBytes(),
            StandardCharsets.UTF_8);
        java.util.Set<String> dropped = new java.util.TreeSet<>();
        for (String line : xml.split("\n")) {
            if (!line.contains("COLUMN IF EXISTS")) continue;
            String[] tok = line.trim().split(" ");   // the table is the fifth token (nexus.<table>), the column the tenth
            dropped.add(tok[4].substring("nexus.".length()) + "." + tok[9]);
        }
        java.util.Set<String> listed = new java.util.TreeSet<>();
        for (String[] tc : Post5ShapeForBackups.droppedNameColumns()) listed.add(tc[0] + "." + tc[1]);
        assertThat(listed).as("non-vacuity: the 17 name columns P4.1 drops").hasSize(17);
        assertThat(dropped).isEqualTo(listed);
        post5.su(ctx -> {
            for (String tc : listed) {
                String[] p = tc.split("\\.");
                assertThat(Post5ShapeForBackups.columnAbsent(ctx, p[0], p[1])).as("%s on the post5 database", tc).isTrue();
            }
            assertThat(Post5ShapeForBackups.columnAbsent(ctx, "catalog_collections", "superseded_by")).isTrue();
            return null;
        });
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
        List<String[]> dropped = Post5ShapeForBackups.droppedNameColumns();
        int removed = 0;
        for (String[] tc : dropped) {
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

        // one registry row becomes a tombstone that shares the label of another, with the third as its successor
        String live = TenantExportBatteryTest.Seed.collection(src, 768);
        String tomb = TenantExportBatteryTest.Seed.collection(src, 384);
        String succ = TenantExportBatteryTest.Seed.collection(src, 1024);
        int nameAt = file.columnIndex("catalog_collections", "name");
        int idAt = file.columnIndex("catalog_collections", "collection_id");
        int successorAt = file.columnIndex("catalog_collections", "superseded_by_id");
        Map<String, Long> srcId = new LinkedHashMap<>();
        for (var r : allRows(file, "catalog_collections")) srcId.put(text(r, nameAt), bigint(r, idAt));
        assertThat(srcId).as("the seed's registry rows").containsKeys(live, tomb, succ);
        long tombSrcId = srcId.get(tomb), liveSrcId = srcId.get(live), succSrcId = srcId.get(succ);
        ImportTestEnv.BackupFile shared = editRows(file, "catalog_collections", rows -> rows.stream().map(r -> {
            if (bigint(r, idAt) != tombSrcId) return r;
            return with(with(r, nameAt, live.getBytes(StandardCharsets.UTF_8)), successorAt, ByteBuffer.allocate(8).putLong(succSrcId).array());
        }).toList());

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

        int examined = 0;
        long onTombstone = 0;
        for (String[] tc : dropped) {
            if (!has(shared, tc[0], tc[2])) continue;
            int at = shared.columnIndex(tc[0], tc[2]);
            Map<Long, Long> expected = new TreeMap<>(java.util.Comparator.nullsFirst(Long::compare));
            for (var r : allRows(shared, tc[0])) {
                Long id = bigint(r, at);
                Long mapped = id == null ? null : toDst.get(id);
                if (id != null && mapped == null) throw new AssertionError(tc[0] + "." + tc[2] + " holds id " + id + ", a collection the registry of the file lacks");
                expected.merge(mapped, 1L, Long::sum);
            }
            Map<Long, Long> actual = post5.su(ctx -> Post5ShapeForBackups.actualIdCounts(ctx, dst, tc[0], tc[2]));
            assertThat(actual).as(tc[0] + "." + tc[2] + " on the restored ids").isEqualTo(expected);
            onTombstone += expected.getOrDefault(tombRow[0], 0L);
            examined++;
        }
        assertThat(examined).as("non-vacuity: id columns compared").isGreaterThan(5);
        assertThat(onTombstone).as("non-vacuity: rows that sit on the tombstone and not on the live row of its label").isPositive();
    }
}
