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


/**
 * RDR-229 P4.1 A4 item 4 (nexus-p2m1x.35): {@link CatalogIdStamps#keepSupersededId(boolean)} on the real POST5. With the registry id-only it reduces to
 * {@code superseded_by_id} as it stands and an UPDATE built on it writes the right values. The zero-argument form, which reads the {@code superseded_by}
 * text, is private to {@code CatalogIdStamps} and reached only from the one-argument form's {@code !idOnly} arm (the compiler holds that); its four callers are
 * driven through their verbs in {@link Rdr229P41KeepSupersededIdCallersPostDropTest}.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41KeepSupersededIdPostDropTest {

    private static final String TENANT = "a4-keep-sid";

    private PostDropWriterEnv world;

    @BeforeAll
    void boot() throws Exception {
        world = PostDropWriterEnv.startBare();
    }

    @AfterAll
    void stop() {
        if (world != null) {
            world.close();
        }
    }

    private Long successorOf(long id) {
        return world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)).fetchOne(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID));
    }

    @Test
    void theIdOnlyFormRendersTheIdColumnAlone() {
        String sql = world.scope.withTenant(TENANT, ctx -> ctx.render(CatalogIdStamps.keepSupersededId(true)));
        assertThat(sql).as("rendered: %s", sql).contains("\"superseded_by_id\"").doesNotContain("\"superseded_by\"")
            .doesNotContain("select").doesNotContain("coalesce");
    }

    @Test
    void anUpdateBuiltOnTheIdOnlyFormWritesTheIdAsItStands_forALiveRowAndATombstone() {
        long live = world.registry(TENANT, "knowledge__a4ks-live__minilm-l6-v2-384__v1", "ks-live-owner");
        long tomb = world.registry(TENANT, "knowledge__a4ks-tomb__minilm-l6-v2-384__v1", "ks-tomb-owner");
        long successor = world.registry(TENANT, "knowledge__a4ks-succ__minilm-l6-v2-384__v1", "ks-succ-owner");
        world.su(ctx -> ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, successor)
            .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(tomb)).execute());

        int touched = world.scope.withTenant(TENANT, ctx -> ctx.update(CATALOG_COLLECTIONS)
            .set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, CatalogIdStamps.keepSupersededId(RegistryIdOnly.now(ctx)))
            .set(CATALOG_COLLECTIONS.DISPLAY_NAME, "a4-kept")
            .where(CATALOG_COLLECTIONS.COLLECTION_ID.in(live, tomb, successor)).execute());

        assertThat(touched).isEqualTo(3);
        assertThat(successorOf(live)).as("a live row stays live").isNull();
        assertThat(successorOf(successor)).as("the successor stays live").isNull();
        assertThat(successorOf(tomb)).as("a tombstone keeps its successor's id").isEqualTo(successor);
    }
}
