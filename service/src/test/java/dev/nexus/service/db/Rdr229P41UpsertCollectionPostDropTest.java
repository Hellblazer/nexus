// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PostDropWriterEnv;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.util.HashMap;
import java.util.Map;

/**
 * RDR-229 P4.1 A3a (nexus-p2m1x.35): {@link CatalogRepository#upsertCollection} on POST5, where {@code catalog_collections.superseded_by} is gone. The
 * INSERT's column list and the revive arm's SET used to name the column. The store is the real POST5 ({@link PostDropWriterEnv#startLatched}: no
 * stand-in column, the latch row there), so a statement that names the column fails 42703, as does the ON CONFLICT arbiter and any registry or label read
 * that still names it; a converted one writes {@code superseded_by_id} alone.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41UpsertCollectionPostDropTest {

    private static final String TENANT = "a3a-upsert";
    private static final String MODEL = "minilm-l6-v2-384";

    private PostDropWriterEnv world;
    private CatalogRepository repo;
    private int seq;

    @BeforeAll
    void boot() throws Exception {
        world = PostDropWriterEnv.startLatched();
        repo = new CatalogRepository(world.scope, () -> true, RenameGuard.open());
    }

    @AfterAll
    void stop() {
        if (world != null) {
            world.close();
        }
    }

    private String label(String tag) {
        return "knowledge__" + tag + (seq++) + "__" + MODEL + "__v1";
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

    private Long successorIdOf(String name) {
        return world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(name))
            .orderBy(CATALOG_COLLECTIONS.COLLECTION_ID.desc()).limit(1).fetchOne(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID));
    }

    private int rowsOf(String name) {
        return world.su(ctx -> ctx.fetchCount(CATALOG_COLLECTIONS,
            CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT).and(CATALOG_COLLECTIONS.NAME.eq(name))));
    }

    @Test
    void aNewRow_isInsertedLive_withoutNamingTheColumn() {
        String name = label("new");
        repo.upsertCollection(TENANT, body(name, "new-owner"));
        assertThat(rowsOf(name)).isEqualTo(1);
        assertThat(successorIdOf(name)).as("live").isNull();
    }

    @Test
    void reUpsertingALiveRow_isANoOp_withoutNamingTheColumn() {
        String name = label("again");
        repo.upsertCollection(TENANT, body(name, "again-owner"));
        repo.upsertCollection(TENANT, body(name, "again-owner"));
        assertThat(rowsOf(name)).isEqualTo(1);
        assertThat(successorIdOf(name)).as("still live").isNull();
    }

    @Test
    void aTombstonesLabel_isTakenByANewLiveRow_andTheTombstoneStaysRetired() {
        // POST5 has no name key (RDR-229 G15): only the live-label arbiter conflicts, so a label held by a tombstone alone is a NEW row, not a revive.
        String name = label("reuse");
        long id = world.registry(TENANT, name, "reuse-owner-1");
        world.su(ctx -> ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, id)
            .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)).execute());   // retired, no successor: its own id

        repo.upsertCollection(TENANT, body(name, "reuse-owner-2"));

        assertThat(rowsOf(name)).as("a tombstone and the new live row").isEqualTo(2);
        assertThat(successorIdOf(name)).as("the newest row of the label is live").isNull();
        Long tombstoneSuccessor = world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)).fetchOne(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID));
        assertThat(tombstoneSuccessor).as("the tombstone is untouched").isEqualTo(id);
    }
}
