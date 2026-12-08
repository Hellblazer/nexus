// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.RegistryLive;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.util.LinkedHashMap;
import java.util.Map;

/**
 * RDR-229 P4.1 step 5, Phase F (nexus-p2m1x.35; marlowe's gap (a)): the registry's old predicate still holds on a store that has not been through step 5. On the
 * stamped pre-drop store, {@code superseded_by} is a column and the {@code superseded_by_id} CHECK is absent and no gate 3 latch row is there, so
 * {@link RegistryLive#liveArbiter()} (the inference predicate of the registry's {@code ON CONFLICT} upserts) is still {@code superseded_by = '' AND superseded_by_id IS NULL},
 * the form that implies the indexes that store has, and a mint works on it. Were the arbiter id-only here, the upsert would find no index to infer (42P10).
 * The other half, the id-only form on the store step 5 leaves, is {@link Rdr229P41Step5RegistryWritersIntegrationTest}.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41Step5OldPredicateIntegrationTest {

    private static final String TENANT = "step5-old-predicate";
    private static final String MODEL = "bge-base-en-v15-768";

    private PostDropWriterEnv env;
    private CatalogRepository repo;

    @BeforeAll
    void start() throws Exception {
        env = PostDropWriterEnv.startPreDrop();
        repo = new CatalogRepository(env.scope);
        // setup: the CHECK is added NOT VALID by vectors-068 and validated later by a CONTINUE changeset; drop it so the store is the one the case names
        env.su(ctx -> {
            ctx.alterTable(DSL.table(DSL.name("nexus", "catalog_collections"))).dropConstraintIfExists(DSL.name("catalog_collections_superseded_by_id_check")).execute();
            return null;
        });
        RegistryLive.resetForTest();   // the form is read from the database, which changed under the cached answer
    }

    @AfterAll
    void stop() {
        if (env != null) env.close();
    }

    private static Map<String, Object> attrs(String owner) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("content_type", "knowledge");
        m.put("owner_id", owner);
        m.put("embedding_model", MODEL);
        m.put("model_version", "v1");
        return m;
    }

    @Test
    void theStoreIsTheOneTheCaseNames_theColumnIsThereAndTheCheckAndTheLatchAreNot() {
        boolean column = env.su(ctx -> ctx.fetchExists(DSL.selectOne().from(DSL.table(DSL.name("information_schema", "columns")))
            .where(DSL.field(DSL.name("table_name"), String.class).eq("catalog_collections"))
            .and(DSL.field(DSL.name("column_name"), String.class).eq("superseded_by"))));
        boolean check = env.su(ctx -> ctx.fetchExists(DSL.selectOne().from(DSL.table(DSL.name("pg_catalog", "pg_constraint")))
            .where(DSL.field(DSL.name("conname"), String.class).eq("catalog_collections_superseded_by_id_check"))));
        boolean latch = env.su(ctx -> ctx.fetchExists(DSL.selectOne().from(DSL.table(DSL.name("nexus", "rdr229_gate_latch")))));
        assertThat(column).as("superseded_by is a column").isTrue();
        assertThat(check).as("the superseded_by_id CHECK is absent").isFalse();
        assertThat(latch).as("no gate 3 latch row").isFalse();
    }

    @Test
    void theArbiterIsTheOldPredicate_andTheWritersAreNotIdOnly() {
        assertThat(env.<Boolean>su(ctx -> RegistryLive.writeIdOnly(ctx))).as("the column is there: writers write the text too").isFalse();
        assertThat(env.<Boolean>su(ctx -> RegistryLive.readIdOnly(ctx))).as("no valid CHECK and no latch: readers read the text too").isFalse();
        String sql = env.su(ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS).where(RegistryLive.liveArbiter()).getSQL(org.jooq.conf.ParamType.INLINED));
        assertThat(sql).as("the old inference predicate: both columns")
            .contains("\"superseded_by\" = ''").contains("\"superseded_by_id\" is null");
    }

    @Test
    void aMintWorksOnIt_andASecondMintOfTheTupleFindsTheSameRow() {
        Map<String, Object> first = repo.mintCollection(TENANT, attrs("old-predicate-owner"), true);
        Map<String, Object> second = repo.mintCollection(TENANT, attrs("old-predicate-owner"), true);
        assertThat(first.get("collection_id")).as("a row was minted").isNotNull();
        assertThat(second.get("collection_id")).as("the upsert inferred the old index and found the row").isEqualTo(first.get("collection_id"));
        Integer rows = env.su(ctx -> ctx.fetchCount(CATALOG_COLLECTIONS,
            CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT).and(CATALOG_COLLECTIONS.OWNER_ID.eq("old-predicate-owner"))));
        assertThat(rows).isEqualTo(1);
    }
}
