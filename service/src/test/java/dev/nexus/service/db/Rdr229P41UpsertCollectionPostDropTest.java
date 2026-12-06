// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PostDropWriterEnv;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.util.HashMap;
import java.util.Map;

/**
 * RDR-229 P4.1 A3a (nexus-p2m1x.35): {@link CatalogRepository#upsertCollection} and the two collection imports
 * ({@link CatalogRepository#importCollection}, {@link CatalogRepository#importCollectionsBatchReport}) on POST5, where {@code catalog_collections.superseded_by} is gone. The
 * INSERT's column list and the revive arm's SET (and each import's INSERT column list) used to name the column; on this store the column is a READ-ONLY stand-in
 * ({@link PostDropWriterEnv#startWithRegistryText}), so a statement that names it fails 428C9 and a converted one writes {@code superseded_by_id} alone.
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
        RegistryIdOnly.forgetForTests();
        world = PostDropWriterEnv.startWithRegistryText();
        repo = new CatalogRepository(world.scope, () -> true, RenameGuard.open());
        // The latch row is there, so the upsert's LabelReserved.requireFree probes the name columns of the name-keyed tables, which POST5 has dropped
        // (42703): it is another session's to make POST5-safe. Bare nullable stand-ins (they never equal a label, so nothing is reserved) let the
        // statements this step owns run. Delete this when LabelReserved stops reading the dropped columns.
        for (LabelReserved.Probe probe : LabelReserved.probes()) {
            world.su(ctx -> ctx.alterTable(DSL.table(DSL.name("nexus", probe.table())))
                .addColumnIfNotExists(DSL.field(DSL.name(probe.nameColumn()), SQLDataType.VARCHAR)).execute());
        }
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
        // RDR-229 § label uniqueness (docs/rdr/rdr-229-collection-name-becomes-a-label.md): "From P4.1, a superseded (tombstoned) row keeps its label for
        // history and releases it, so the label can be reused."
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

    private Long idOf(String name) {
        return world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(name))
            .orderBy(CATALOG_COLLECTIONS.COLLECTION_ID.desc()).limit(1).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID));
    }

    @Test
    void importCollection_aNewRow_isInsertedLive_withoutNamingTheColumn() {
        String name = label("impone");
        repo.importCollection(TENANT, body(name, "impone-owner"));
        assertThat(rowsOf(name)).isEqualTo(1);
        assertThat(successorIdOf(name)).as("live").isNull();
    }

    @Test
    void importCollection_aTombstoneNamingALiveRow_isStampedWithThatRowsId() {
        String live = label("implive");
        String old = label("impold");
        repo.upsertCollection(TENANT, body(live, "implive-owner"));
        Map<String, Object> tomb = body(old, "impold-owner");
        tomb.put("superseded_by", live);
        repo.importCollection(TENANT, tomb);
        assertThat(successorIdOf(old)).as("the successor's id, by the stamp").isEqualTo(idOf(live));
    }

    @Test
    void importCollectionsBatch_newRows_areInsertedLive_andATombstoneIsStamped() {
        String live = label("impbl");
        String plain = label("impbp");
        String old = label("impbo");
        Map<String, Object> tomb = body(old, "impbo-owner");
        tomb.put("superseded_by", live);
        var result = repo.importCollectionsBatchReport(TENANT,
            java.util.List.of(body(live, "impbl-owner"), body(plain, "impbp-owner"), tomb));
        assertThat(result.imported()).isEqualTo(3);
        assertThat(successorIdOf(live)).as("live").isNull();
        assertThat(successorIdOf(plain)).as("live").isNull();
        assertThat(successorIdOf(old)).as("the successor's id, by the stamp").isEqualTo(idOf(live));
    }
}
