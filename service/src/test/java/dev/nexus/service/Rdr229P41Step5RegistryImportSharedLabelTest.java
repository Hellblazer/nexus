// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import dev.nexus.service.db.ImportLabelRefusals;
import dev.nexus.service.db.TenantScope;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * RDR-229 P4.1 step 5 (nexus-p2m1x.35, restore-ids, linda's A5): the collection import takes its rows on the label-only wire, and after step 5 a tombstone and a live row
 * may share a label. The collapse is by (label, state) and the existence check is by state: a tombstone and a live row of one label import as two rows, a label held only as a
 * tombstone does not skip a live import, a tombstone re-sent is skipped, and two rows of one label and state (in the file, or already in the registry) are refused by name.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41Step5RegistryImportSharedLabelTest {

    private static final String SUFFIX = "__bge-base-en-v15-768__v1";

    private PostDropWriterEnv world;
    private CatalogRepository repo;
    private int seq;

    @BeforeAll
    void boot() throws Exception {
        world = PostDropWriterEnv.start();
        repo = new CatalogRepository(world.scope, () -> true, LatchedRename.guard());
    }

    @AfterAll
    void stop() {
        if (world != null) world.close();
    }

    private String tenant() {
        String t = "p41-a5-" + (seq++);
        world.su(ctx -> {
            PgContainerHelper.ensureTenantPartitions(ctx, t);
            return null;
        });
        return t;
    }

    private static Map<String, Object> row(String name, String owner, String supersededBy) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("name", name);
        m.put("content_type", "knowledge");
        m.put("owner_id", owner);
        m.put("embedding_model", "bge-base-en-v15-768");
        m.put("model_version", "v1");
        m.put("superseded_by", supersededBy);
        return m;
    }

    /** The (superseded_by_id is set, id) pairs of the tenant's rows of {@code name}. */
    private Map<Long, Boolean> rowsOf(String tenant, String name) {
        return world.su(ctx -> {
            Map<Long, Boolean> m = new LinkedHashMap<>();
            ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID, CATALOG_COLLECTIONS.SUPERSEDED_BY_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.NAME.eq(name)).orderBy(CATALOG_COLLECTIONS.COLLECTION_ID)
                .fetch().forEach(r -> m.put(r.value1(), r.value2() != null));
            return m;
        });
    }

    @Test
    void aTombstoneAndALiveRowOfOneLabelImportAsTwoRows() {
        String t = tenant();
        String x = "knowledge__a5-x" + SUFFIX;
        String y = "knowledge__a5-y" + SUFFIX;
        var result = repo.importCollectionsBatchReport(t, List.of(row(x, "o1", y), row(x, "o1", ""), row(y, "o2", "")));
        assertThat(result.refused()).as("nothing is refused").isEmpty();
        Map<Long, Boolean> xs = rowsOf(t, x);
        assertThat(xs).as("two rows of the label, one live and one tombstone").hasSize(2);
        assertThat(xs.values()).containsExactlyInAnyOrder(true, false);
        Long yId = world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.TENANT_ID.eq(t))
            .and(CATALOG_COLLECTIONS.NAME.eq(y)).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID));
        Long tombstonesSuccessor = world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID).from(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.TENANT_ID.eq(t))
            .and(CATALOG_COLLECTIONS.NAME.eq(x)).and(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.isNotNull()).fetchOne(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID));
        assertThat(tombstonesSuccessor).as("the tombstone names y's row").isEqualTo(yId);
    }

    @Test
    void aLabelHeldOnlyAsATombstoneDoesNotSkipALiveImportAndATombstoneIsNotImportedTwice() {
        String t = tenant();
        String x = "knowledge__a5-tx" + SUFFIX;
        String y = "knowledge__a5-ty" + SUFFIX;
        repo.importCollectionsBatchReport(t, List.of(row(x, "o1", y), row(y, "o2", "")));
        assertThat(rowsOf(t, x).values()).as("the target holds x only as a tombstone").containsExactly(true);
        repo.importCollectionsBatchReport(t, List.of(row(x, "o1", "")));
        assertThat(rowsOf(t, x).values()).as("the live import landed beside the tombstone").containsExactlyInAnyOrder(true, false);
        repo.importCollectionsBatchReport(t, List.of(row(x, "o1", y), row(x, "o1", "")));
        assertThat(rowsOf(t, x)).as("re-sending both skips both: no duplicate of either state").hasSize(2);
    }

    @Test
    void theSingleRowImportOfALiveRowOntoATombstoneOnlyLabelIsNotSkipped() {
        String t = tenant();
        String x = "knowledge__a5-sx" + SUFFIX;
        String y = "knowledge__a5-sy" + SUFFIX;
        repo.importCollectionsBatchReport(t, List.of(row(x, "o1", y), row(y, "o2", "")));
        assertThat(rowsOf(t, x).values()).as("the target holds x only as a tombstone").containsExactly(true);
        repo.importCollection(t, row(x, "o1", ""));
        assertThat(rowsOf(t, x).values()).containsExactlyInAnyOrder(true, false);
        repo.importCollection(t, row(x, "o1", ""));
        assertThat(rowsOf(t, x)).as("the live row, sent again, is skipped").hasSize(2);
    }

    /** tamsin's blocker: two tombstones of one label are normal after step 5 (create, delete, create, delete), and they refuse their own state alone, never the label's live row. */
    @Test
    void twoTombstonesOfALabelInTheFileRefuseOnlyTheTombstonesAndTheLiveRowImports() {
        String t = tenant();
        String foo = "knowledge__a5-ft" + SUFFIX;
        String y = "knowledge__a5-fy" + SUFFIX;
        repo.importCollectionsBatchReport(t, List.of(row(y, "o2", "")));
        var result = repo.importCollectionsBatchReport(t, List.of(row(foo, "o1", y), row(foo, "o3", y), row(foo, "o4", "")));
        assertThat(rowsOf(t, foo).values()).as("the live row imported, the tombstones did not").containsExactly(false);
        assertThat(result.imported()).as("the live row and nothing of the refused state").isEqualTo(1);
        assertThat(result.refused()).as("the tombstones are refused, as one (label, state), by name").singleElement().satisfies(r -> {
            assertThat(r.name()).isEqualTo(foo);
            assertThat(r.rule()).isEqualTo(ImportLabelRefusals.DUPLICATE_RULE);
            assertThat(r.reason()).startsWith("tombstones");
        });
    }

    @Test
    void aRegistryHoldingTwoTombstonesOfALabelRefusesTheTombstoneAndStillTakesTheLiveRow() {
        String t = tenant();
        String foo = "knowledge__a5-gt" + SUFFIX;
        String y = "knowledge__a5-gy" + SUFFIX;
        repo.importCollectionsBatchReport(t, List.of(row(foo, "o1", y), row(y, "o2", "")));
        world.su(ctx -> {
            Rdr229P41Step4RestoreIdsTest.cloneRegistryRowAsTombstone(ctx, t, rowsOf(t, foo).keySet().iterator().next());
            return null;
        });
        assertThat(rowsOf(t, foo).values()).as("non-vacuity: two tombstones of the label").containsExactly(true, true);
        var result = repo.importCollectionsBatchReport(t, List.of(row(foo, "o1", y), row(foo, "o5", "")));
        assertThat(rowsOf(t, foo).values()).as("the live row landed beside the two tombstones").containsExactlyInAnyOrder(true, true, false);
        assertThat(result.refused()).singleElement().satisfies(r -> {
            assertThat(r.name()).isEqualTo(foo);
            assertThat(r.rule()).isEqualTo(ImportLabelRefusals.DUPLICATE_RULE);
            assertThat(r.reason()).startsWith("tombstones");
        });
    }

    @Test
    void theSingleRowImportOfALiveRowIsNotRefusedWhenTheRegistryHoldsTwoTombstonesOfItsLabel() {
        String t = tenant();
        String foo = "knowledge__a5-ht" + SUFFIX;
        String y = "knowledge__a5-hy" + SUFFIX;
        repo.importCollectionsBatchReport(t, List.of(row(foo, "o1", y), row(y, "o2", "")));
        world.su(ctx -> {
            Rdr229P41Step4RestoreIdsTest.cloneRegistryRowAsTombstone(ctx, t, rowsOf(t, foo).keySet().iterator().next());
            return null;
        });
        repo.importCollection(t, row(foo, "o6", ""));
        assertThat(rowsOf(t, foo).values()).containsExactlyInAnyOrder(true, true, false);
    }

    /** Before step 5 the registry keys a label once: the last row of a label in the file wins and existence is by name, as before this change. */
    @Test
    void beforeStep5TheLastRowOfALabelWinsAndExistenceIsByName() throws Exception {
        ImportTestEnv pre = ImportTestEnv.startPostDrop(Shape.POST4);
        try {
            var repo4 = new CatalogRepository(new TenantScope(pre.ds), () -> true, LatchedRename.guard());
            String t = "p41-a5-pre";
            pre.su(ctx -> {
                PgContainerHelper.ensureTenantPartitions(ctx, t);
                return null;
            });
            String x = "knowledge__a5-px" + SUFFIX;
            var result = repo4.importCollectionsBatchReport(t, List.of(row(x, "o1", ""), row(x, "o3", "")));
            assertThat(result.refused()).isEmpty();
            var owners = pre.su(ctx -> ctx.select(CATALOG_COLLECTIONS.OWNER_ID).from(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.TENANT_ID.eq(t))
                .and(CATALOG_COLLECTIONS.NAME.eq(x)).fetch(CATALOG_COLLECTIONS.OWNER_ID));
            assertThat(owners).as("one row of the label: the last occurrence").containsExactly("o3");
            repo4.importCollectionsBatchReport(t, List.of(row(x, "o9", "")));
            long rows = pre.su(ctx -> (long) ctx.fetchCount(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID.eq(t).and(CATALOG_COLLECTIONS.NAME.eq(x))));
            assertThat(rows).as("an existing name is skipped, by name").isEqualTo(1);
        } finally {
            pre.close();
        }
    }

    /**
     * I2: a tombstone sent for a label the registry holds live imports as a tombstone beside it (it is inserted already stamped, so it never sits live and never meets the
     * live-label index): the live row is untouched, the tombstone names its successor, and the row counts as imported.
     */
    @Test
    void aTombstoneForALabelTheRegistryHoldsLiveImportsBesideItAndNamesItsSuccessor() {
        String t = tenant();
        String x = "knowledge__a5-bx" + SUFFIX;
        String y = "knowledge__a5-by" + SUFFIX;
        repo.importCollectionsBatchReport(t, List.of(row(x, "o1", ""), row(y, "o2", "")));
        Map<Long, Boolean> before = rowsOf(t, x);
        assertThat(before.values()).containsExactly(false);
        long liveX = before.keySet().iterator().next();
        var result = repo.importCollectionsBatchReport(t, List.of(row(x, "o7", y)));
        assertThat(result.refused()).isEmpty();
        assertThat(result.imported()).isEqualTo(1);
        Map<Long, Boolean> after = rowsOf(t, x);
        assertThat(after.values()).as("the tombstone landed beside the live row").containsExactlyInAnyOrder(true, false);
        assertThat(after.get(liveX)).as("the live row is untouched (still live)").isFalse();
        Long yId = world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.TENANT_ID.eq(t))
            .and(CATALOG_COLLECTIONS.NAME.eq(y)).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID));
        Long successor = world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID).from(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.TENANT_ID.eq(t))
            .and(CATALOG_COLLECTIONS.NAME.eq(x)).and(CATALOG_COLLECTIONS.COLLECTION_ID.ne(liveX)).fetchOne(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID));
        assertThat(successor).as("the tombstone names y's row, not the preset").isEqualTo(yId);
        // and the single-row import does the same for a second label
        String z = "knowledge__a5-bz" + SUFFIX;
        repo.importCollection(t, row(z, "o8", ""));
        repo.importCollection(t, row(z, "o9", y));
        assertThat(rowsOf(t, z).values()).as("the single-row import: a tombstone beside the live row, the live row still live").containsExactlyInAnyOrder(true, false);
    }

    /** I3 and I5: a tombstone re-sent ALONE against a registry that holds only that tombstone is skipped (no duplicate); against two tombstones it is refused by its state. */
    @Test
    void aTombstoneSentAgainAloneIsSkippedAndAgainstTwoTombstonesRefused() {
        String t = tenant();
        String foo = "knowledge__a5-rt" + SUFFIX;
        String y = "knowledge__a5-ry" + SUFFIX;
        repo.importCollectionsBatchReport(t, List.of(row(foo, "o1", y), row(y, "o2", "")));
        assertThat(rowsOf(t, foo).values()).containsExactly(true);
        var again = repo.importCollectionsBatchReport(t, List.of(row(foo, "o1", y)));
        assertThat(again.refused()).isEmpty();
        assertThat(rowsOf(t, foo).values()).as("no live row hides the duplicate: it is skipped, so the registry still holds one tombstone").containsExactly(true);
        world.su(ctx -> {
            Rdr229P41Step4RestoreIdsTest.cloneRegistryRowAsTombstone(ctx, t, rowsOf(t, foo).keySet().iterator().next());
            return null;
        });
        var onTwo = repo.importCollectionsBatchReport(t, List.of(row(foo, "o1", y)));
        assertThat(onTwo.refused()).singleElement().satisfies(r -> assertThat(r.rule()).isEqualTo(ImportLabelRefusals.DUPLICATE_RULE));
        assertThat(rowsOf(t, foo)).hasSize(2);
    }

    /** I4: a tombstone whose successor label has both states in the batch names the successor's LIVE row, not that label's tombstone and not itself. */
    @Test
    void aTombstonesSuccessorIsTheLiveRowOfALabelThatHasBothStatesInTheBatch() {
        String t = tenant();
        String a = "knowledge__a5-sa" + SUFFIX;
        String b = "knowledge__a5-sb" + SUFFIX;
        String c = "knowledge__a5-sc" + SUFFIX;
        repo.importCollectionsBatchReport(t, List.of(row(a, "o1", b), row(b, "o2", c), row(b, "o2", ""), row(c, "o3", "")));
        Long liveB = world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.TENANT_ID.eq(t))
            .and(CATALOG_COLLECTIONS.NAME.eq(b)).and(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.isNull()).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID));
        Long liveC = world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.TENANT_ID.eq(t))
            .and(CATALOG_COLLECTIONS.NAME.eq(c)).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID));
        Long aSuccessor = world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID).from(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.TENANT_ID.eq(t))
            .and(CATALOG_COLLECTIONS.NAME.eq(a)).fetchOne(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID));
        Long bTombSuccessor = world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID).from(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.TENANT_ID.eq(t))
            .and(CATALOG_COLLECTIONS.NAME.eq(b)).and(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.isNotNull()).fetchOne(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID));
        assertThat(liveB).isNotNull();
        assertThat(aSuccessor).as("a's tombstone names b's live row").isEqualTo(liveB);
        assertThat(bTombSuccessor).as("b's own tombstone names c's live row").isEqualTo(liveC);
    }

    /** I1: two imports of one file at once leave one row per (label, state): the registry import is serialised per tenant. */
    @Test
    void twoConcurrentImportsOfOneFileLeaveOneTombstone() throws Exception {
        for (int round = 0; round < 6; round++) {
            String t = tenant();
            String foo = "knowledge__a5-cx" + SUFFIX;
            String y = "knowledge__a5-cy" + SUFFIX;
            List<Map<String, Object>> file = List.of(row(foo, "o1", y), row(foo, "o1", ""), row(y, "o2", ""));
            var barrier = new java.util.concurrent.CyclicBarrier(2);
            var pool = java.util.concurrent.Executors.newFixedThreadPool(2);
            try {
                var futures = new java.util.ArrayList<java.util.concurrent.Future<?>>();
                for (int i = 0; i < 2; i++) {
                    futures.add(pool.submit(() -> {
                        barrier.await();
                        return repo.importCollectionsBatchReport(t, file);
                    }));
                }
                for (var f : futures) f.get();
            } finally {
                pool.shutdownNow();
            }
            assertThat(rowsOf(t, foo).values()).as("round %d: one tombstone and one live row of the label", round).containsExactlyInAnyOrder(true, false);
        }
    }

    /**
     * A tombstone whose successor label is in neither the file nor the registry names its own row (the "retired, no successor" convention), through the batch and the single-row
     * path, and the placeholder 0 the INSERT carries is never left on a row.
     */
    @Test
    void aTombstoneWhoseSuccessorIsNowhereNamesItsOwnRowAndLeavesNoPlaceholder() {
        String t = tenant();
        String gone = "knowledge__a5-gone" + SUFFIX;
        String viaBatch = "knowledge__a5-nb" + SUFFIX;
        String viaSingle = "knowledge__a5-ns" + SUFFIX;
        repo.importCollectionsBatchReport(t, List.of(row(viaBatch, "o1", gone)));
        repo.importCollection(t, row(viaSingle, "o2", gone));
        for (String label : List.of(viaBatch, viaSingle)) {
            var r = world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID, CATALOG_COLLECTIONS.SUPERSEDED_BY_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(t)).and(CATALOG_COLLECTIONS.NAME.eq(label)).fetchOne());
            assertThat(r).as("%s imported", label).isNotNull();
            assertThat(r.value2()).as("%s names its own row", label).isEqualTo(r.value1());
        }
        long placeholders = world.su(ctx -> (long) ctx.fetchCount(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID.eq(t).and(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.eq(0L))));
        assertThat(placeholders).as("no row keeps the INSERT's placeholder").isZero();
    }

    @Test
    void twoRowsOfOneLabelAndStateAreRefusedByName() {
        String t = tenant();
        String x = "knowledge__a5-dx" + SUFFIX;
        String y = "knowledge__a5-dy" + SUFFIX;
        // in the file: two live rows of one label
        var live = repo.importCollectionsBatchReport(t, List.of(row(x, "o1", ""), row(x, "o3", ""), row(y, "o2", "")));
        assertThat(live.refused()).singleElement().satisfies(r -> {
            assertThat(r.name()).isEqualTo(x);
            assertThat(r.rule()).isEqualTo(ImportLabelRefusals.DUPLICATE_RULE);
        });
        assertThat(rowsOf(t, x)).as("the refused label imported nothing").isEmpty();
        assertThat(rowsOf(t, y)).as("the rest of the batch went on").hasSize(1);
        // in the file: two tombstones of one label
        String z = "knowledge__a5-dz" + SUFFIX;
        var tombs = repo.importCollectionsBatchReport(t, List.of(row(z, "o4", y), row(z, "o5", y)));
        assertThat(tombs.refused()).singleElement().satisfies(r -> assertThat(r.rule()).isEqualTo(ImportLabelRefusals.DUPLICATE_RULE));
        // on the target: two tombstones of one label already, and a tombstone of it is sent
        String w = "knowledge__a5-dw" + SUFFIX;
        repo.importCollectionsBatchReport(t, List.of(row(w, "o6", y)));
        world.su(ctx -> {
            Rdr229P41Step4RestoreIdsTest.cloneRegistryRowAsTombstone(ctx, t, rowsOf(t, w).keySet().iterator().next());
            return null;
        });
        assertThat(rowsOf(t, w).values()).as("non-vacuity: the target holds two tombstones of the label").containsExactly(true, true);
        var onTarget = repo.importCollectionsBatchReport(t, List.of(row(w, "o6", y)));
        assertThat(onTarget.refused()).singleElement().satisfies(r -> {
            assertThat(r.name()).isEqualTo(w);
            assertThat(r.rule()).isEqualTo(ImportLabelRefusals.DUPLICATE_RULE);
        });
        assertThat(rowsOf(t, w)).as("nothing was added").hasSize(2);
    }
}
