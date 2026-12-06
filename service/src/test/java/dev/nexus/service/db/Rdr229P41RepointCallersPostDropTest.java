// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.LatchedRename;
import dev.nexus.service.PostDropWriterEnv;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.util.HashMap;
import java.util.List;
import java.util.Map;

/**
 * RDR-229 P4.1 A4 item 5 (nexus-p2m1x.35): {@link CollectionTombstones#repointTombstonesNaming} returns 0 once {@code superseded_by} is gone (the guard
 * sits inside it, so a tombstone, which names its successor by id alone, has no label to be repointed by). Its four callers still call it on POST5, so
 * each is driven here through the real repository verb, with a retired row that has no successor (the id it points at is its own, the shape the
 * label-keyed repoint used to fix) present in the tenant: the verb finishes without error, did its own work (the row it registers, imports or renames
 * is there), and the retired row is exactly as it was. The callers: {@code CatalogRepository.upsertCollection} (a fresh row), the single
 * {@code importCollection}, {@code importCollectionsBatchReport}, and {@code CollectionOneRowRename.apply}.
 *
 * <p>The guard issues no statement, so a caller that stopped calling it would leave every effect below as it is. Each test therefore also asserts that the guard was
 * reached exactly once ({@link CollectionTombstones#idOnlyNoOps}); with the guard deleted, the statement it guards fails 42703 here instead.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41RepointCallersPostDropTest {

    private static final String TENANT = "a4-repoint-callers";
    private static final String MODEL = "minilm-l6-v2-384";

    private PostDropWriterEnv world;
    private CatalogRepository repo;
    private int seq;

    @BeforeAll
    void boot() throws Exception {
        world = PostDropWriterEnv.startLatched();
        repo = new CatalogRepository(world.scope, () -> true, LatchedRename.guard());
    }

    @AfterAll
    void stop() {
        if (world != null) {
            world.close();
        }
    }

    private String label(String tag) {
        return "knowledge__a4rp" + tag + (seq++) + "__" + MODEL + "__v1";
    }

    private static Map<String, Object> body(String name, String owner) {
        Map<String, Object> m = new HashMap<>();
        m.put("name", name);
        m.put("content_type", "knowledge");
        m.put("owner_id", owner);
        m.put("embedding_model", MODEL);
        m.put("model_version", "v1");
        return m;
    }

    /** A retired row with no successor: its superseded_by_id is its own collection_id. Answers that id. */
    private long retiredNoSuccessor(String tag) {
        long id = world.registry(TENANT, label("ret" + tag), "rp-ret-" + tag + "-owner");
        world.su(ctx -> ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, id)
            .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)).execute());
        return id;
    }

    private Long successorOf(long id) {
        return world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)).fetchOne(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID));
    }

    private int rowsOf(String name) {
        return world.su(ctx -> ctx.fetchCount(CATALOG_COLLECTIONS,
            CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT).and(CATALOG_COLLECTIONS.NAME.eq(name))));
    }

    @Test
    void upsertCollection_aFreshRow_callsTheRepointAndItChangesNothing() {
        long retired = retiredNoSuccessor("up");
        long noOps = CollectionTombstones.idOnlyNoOps();
        String name = label("up");
        repo.upsertCollection(TENANT, body(name, "rp-up-owner"));
        assertThat(rowsOf(name)).as("the fresh row landed, so the repoint after it was reached").isEqualTo(1);
        assertThat(CollectionTombstones.idOnlyNoOps() - noOps).as("the repoint was called once and returned at its guard").isEqualTo(1);
        assertThat(successorOf(retired)).as("the retired row is untouched").isEqualTo(retired);
    }

    @Test
    void importCollection_aNewRow_callsTheRepointAndItChangesNothing() {
        long retired = retiredNoSuccessor("io");
        long noOps = CollectionTombstones.idOnlyNoOps();
        String name = label("io");
        repo.importCollection(TENANT, body(name, "rp-io-owner"));
        assertThat(rowsOf(name)).as("the row landed, so the repoint after it was reached").isEqualTo(1);
        assertThat(CollectionTombstones.idOnlyNoOps() - noOps).as("the repoint was called once and returned at its guard").isEqualTo(1);
        assertThat(successorOf(retired)).as("the retired row is untouched").isEqualTo(retired);
    }

    @Test
    void importCollectionsBatchReport_newRows_callsTheRepointAndItChangesNothing() {
        long retired = retiredNoSuccessor("ib");
        long noOps = CollectionTombstones.idOnlyNoOps();
        String a = label("iba");
        String b = label("ibb");
        var result = repo.importCollectionsBatchReport(TENANT, List.of(body(a, "rp-iba-owner"), body(b, "rp-ibb-owner")));
        assertThat(result.imported()).as("both rows landed, so the repoint after the chunk was reached").isEqualTo(2);
        assertThat(CollectionTombstones.idOnlyNoOps() - noOps).as("the repoint was called once and returned at its guard").isEqualTo(1);
        assertThat(successorOf(retired)).as("the retired row is untouched").isEqualTo(retired);
    }

    @Test
    void theOneRowRename_callsTheRepointAndItChangesNothing() {
        long retired = retiredNoSuccessor("rn");
        long noOps = CollectionTombstones.idOnlyNoOps();
        String from = label("rnfrom");
        String to = label("rnto");
        long id = world.registry(TENANT, from, "rp-rn-owner");

        repo.renameCollection(TENANT, from, to);

        Long renamedId = world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(to)).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID));
        assertThat(renamedId).as("the row kept its id under the new label, so the repoint after the rename was reached").isEqualTo(id);
        assertThat(rowsOf(from)).as("the old label is gone, no tombstone is written").isZero();
        assertThat(CollectionTombstones.idOnlyNoOps() - noOps).as("the repoint was called once and returned at its guard").isEqualTo(1);
        assertThat(successorOf(retired)).as("the retired row is untouched").isEqualTo(retired);
    }
}
