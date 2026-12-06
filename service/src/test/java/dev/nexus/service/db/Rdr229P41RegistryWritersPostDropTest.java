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

import java.util.List;

/**
 * RDR-229 P4.1 A3b (nexus-p2m1x.35): the writers of {@code catalog_collections.superseded_by} on POST5 as it is, the column gone, so the answer of
 * {@link RegistryIdOnly} is true. What runs here is what reads no registry column on its way: {@code repointTombstonesNaming} (id-only: nothing to
 * go by, so it returns before it reads). Every other writer reaches a registry read that still names the column ({@code CollectionIdReads.live},
 * {@code liveFirst}, {@code CollectionRegistry}: another branch's), and a stand-in column to let those reads run would make the answer false, so
 * their id-only arms are covered after the merge. Their both-columns arm runs on the head schema in {@link Rdr229P41RegistryWritersTest}.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41RegistryWritersPostDropTest {

    private static final String TENANT = "a3b-registry";

    private PostDropWriterEnv world;

    @BeforeAll
    void boot() throws Exception {
        RegistryIdOnly.forgetForTests();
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
    void theAnswerIsIdOnly_becauseTheColumnIsGone() {
        assertThat(world.scope.withTenant(TENANT, RegistryIdOnly::now)).isTrue();
    }

    @Test
    void repointTombstonesNaming_hasNoLabelToGoBy_andWritesNothing() {
        String yName = "knowledge__a3brn-y__minilm-l6-v2-384__v1";
        long y = world.registry(TENANT, yName, "rn-y-owner");
        long t = world.registry(TENANT, "knowledge__a3brn-t__minilm-l6-v2-384__v1", "rn-t-owner");
        world.su(ctx -> ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, t)
            .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(t)).execute());   // retired, no successor: its own id

        int moved = world.scope.withTenant(TENANT, ctx -> CollectionTombstones.repointTombstonesNaming(ctx, TENANT, List.of(yName)));

        assertThat(moved).isZero();
        assertThat(successorOf(t)).as("the tombstone keeps its id").isEqualTo(t);
        assertThat(successorOf(y)).isNull();
    }
}
