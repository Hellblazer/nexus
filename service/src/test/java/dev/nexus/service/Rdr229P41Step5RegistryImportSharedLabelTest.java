// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.ImportLabelRefusals;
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
