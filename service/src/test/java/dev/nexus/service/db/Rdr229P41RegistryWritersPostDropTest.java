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
 * RDR-229 P4.1 A3b (nexus-p2m1x.35): the writers of {@code catalog_collections.superseded_by} on the real POST5, the column gone and no stand-in for it,
 * so the answer of {@link RegistryIdOnly} is true and a statement, a registry read or an ON CONFLICT arbiter that names the column fails 42703. Every writer
 * runs its id-only arm here (supersede, repoint, stamp, and a stamp whose successor has no row); their both-columns arm runs on the head schema in
 * {@link Rdr229P41RegistryWritersTest}.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41RegistryWritersPostDropTest {

    private static final String TENANT = "a3b-registry";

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
    void theAnswerIsIdOnly_becauseTheColumnIsGone() {
        assertThat(world.scope.withTenant(TENANT, RegistryIdOnly::now)).isTrue();
    }

    @Test
    void supersede_retiresTheRowByTheSuccessorsId_withNoColumnToSet() {
        String xName = "knowledge__a3bss-x__minilm-l6-v2-384__v1", yName = "knowledge__a3bss-y__minilm-l6-v2-384__v1";
        long x = world.registry(TENANT, xName, "ss-x-owner");
        long y = world.registry(TENANT, yName, "ss-y-owner");

        int retired = world.scope.withTenant(TENANT, ctx -> CollectionTombstones.supersede(ctx, TENANT, xName, yName, y, () -> true));

        assertThat(retired).isEqualTo(1);
        assertThat(successorOf(x)).as("x is retired to y").isEqualTo(y);
        assertThat(successorOf(y)).as("y stays live").isNull();
    }

    @Test
    void repointTombstones_movesTheTombstonesOfOneIdToAnother_withNoColumnToSet() {
        long from = world.registry(TENANT, "knowledge__a3brp-f__minilm-l6-v2-384__v1", "rp-f-owner");
        long to = world.registry(TENANT, "knowledge__a3brp-g__minilm-l6-v2-384__v1", "rp-g-owner");
        long t = world.registry(TENANT, "knowledge__a3brp-t__minilm-l6-v2-384__v1", "rp-t-owner");
        world.su(ctx -> ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, from)
            .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(t)).execute());

        int moved = world.scope.withTenant(TENANT, ctx -> CollectionTombstones.repointTombstones(ctx, TENANT, from, to));

        assertThat(moved).isEqualTo(1);
        assertThat(successorOf(t)).as("t names the new successor").isEqualTo(to);
    }

    @Test
    void stampTombstone_givesARetiredRowItsSuccessorsId_withNoColumnToSet() {
        String xName = "knowledge__a3bst-x__minilm-l6-v2-384__v1", yName = "knowledge__a3bst-y__minilm-l6-v2-384__v1";
        long x = world.registry(TENANT, xName, "st-x-owner");
        long y = world.registry(TENANT, yName, "st-y-owner");

        world.scope.withTenant(TENANT, ctx -> {
            CollectionTombstones.stampTombstone(ctx, TENANT, xName, yName);
            return null;
        });

        assertThat(successorOf(x)).as("x is retired to y").isEqualTo(y);
        assertThat(successorOf(y)).as("y stays live").isNull();
    }

    @Test
    void stampTombstone_withASuccessorThatHasNoRow_isRetiredNoSuccessor() {
        String xName = "knowledge__a3bsn-x__minilm-l6-v2-384__v1";
        long x = world.registry(TENANT, xName, "sn-x-owner");

        world.scope.withTenant(TENANT, ctx -> {
            CollectionTombstones.stampTombstone(ctx, TENANT, xName, "knowledge__a3bsn-gone__minilm-l6-v2-384__v1");
            return null;
        });

        assertThat(successorOf(x)).as("a successor that was never registered: the row's own id").isEqualTo(x);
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
