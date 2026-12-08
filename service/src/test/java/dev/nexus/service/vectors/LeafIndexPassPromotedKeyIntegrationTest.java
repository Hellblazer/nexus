// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.IdKeyIndexProbe;
import dev.nexus.service.IdKeyIndexProbe.Idx;
import dev.nexus.service.PgCatalogProbes;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.Timeout;

import java.util.Arrays;
import java.util.List;
import java.util.concurrent.TimeUnit;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-229 P4.1 step 0, A2 (nexus-p2m1x.35): the per-leaf pass reads the parent's id key as a constraint of either kind. At P4.1's step 4
 * {@code taxonomy_centroids} swaps its name-key PRIMARY KEY for one on the id key, so the id key's constraint is a 'p', not a 'u'. A pass
 * that finds only 'u' constraints sees no constraint on a finished chain: {@code chainComplete} is false, so it plans the attach again and
 * stacks a UNIQUE constraint beside the primary key (a second unique index on every leaf).
 */
@Tag("integration")
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
@Timeout(value = 300, unit = TimeUnit.SECONDS, threadMode = Timeout.ThreadMode.SEPARATE_THREAD)
class LeafIndexPassPromotedKeyIntegrationTest extends LeafIndexPassTestBase {

    @Test
    void afterTheCentroidsKeyIsAPrimaryKeyTheChainIsCompleteAndAPassAddsNoSecondKey() throws Exception {
        String tenant = newTenant("p41pk");
        collection(tenant, name(tenant, "a"), 3);
        var first = openPass().runOnce();
        assertThat(first.registered()).as("precondition: the first pass built and registered both swaps")
            .containsExactlyInAnyOrder(CHUNKS_SWAP, CENTROIDS_SWAP);

        var key = IdKeyIndexProbe.KEYS.stream().filter(k -> k.table().equals("taxonomy_centroids")).findFirst().orElseThrow();
        var passKey = LeafIndexPass.KEYS.stream().filter(k -> k.table().equals("taxonomy_centroids")).findFirst().orElseThrow();
        var table = DSL.table(DSL.name("nexus", key.table()));
        String uniqueRoot = asOwner(ctx -> IdKeyIndexProbe.indexes(ctx, key)).stream().filter(i -> i.level() == 0).findFirst().orElseThrow()
            .constraint();
        String oldPk = asOwner(ctx -> PgCatalogProbes.constraintDefinitionsIn(ctx, List.of("nexus")).stream()
            .filter(c -> c.table().equals(key.table()) && c.conname().equals("taxonomy_centroids_pk")).map(c -> c.definition()).findFirst()
            .orElseThrow());
        var oldPkColumns = Arrays.stream(oldPk.substring(oldPk.indexOf('(') + 1, oldPk.lastIndexOf(')')).split(", "))
            .map(c -> DSL.field(DSL.name(c))).toList();
        // the swap step 4 makes: the UNIQUE the pass attached gives way to a primary key on the same columns
        asOwner(ctx -> {
            ctx.alterTable(table).dropConstraint(DSL.name(uniqueRoot)).execute();
            ctx.alterTable(table).dropConstraint(DSL.name("taxonomy_centroids_pk")).execute();
            return ctx.alterTable(table).add(DSL.constraint(DSL.name("p41_fixture_taxonomy_centroids_cid_pk"))
                .primaryKey(Arrays.stream(key.columns().split(", ")).map(c -> DSL.field(DSL.name(c))).toList())).execute();
        });
        try {
            List<Idx> before = asSuperuser(su -> IdKeyIndexProbe.indexes(su, key));
            assertThat(before.stream().filter(i -> i.level() == 0).toList()).as("precondition: one key on the parent, the primary key's")
                .hasSize(1);

            boolean complete = asSuperuser(su -> LeafIndexPass.chainComplete(su, passKey));
            assertThat(complete)
                .as("the chain is complete: every level has a valid, attached index that backs the id key's constraint, a primary key too")
                .isTrue();

            var again = openPass().runOnce();
            assertThat(again.built()).as("a pass after the swap builds no index").isZero();
            assertThat(again.dropped()).isZero();
            List<Idx> after = asSuperuser(su -> IdKeyIndexProbe.indexes(su, key));
            assertThat(after.stream().map(Idx::index).sorted().toList()).as("and adds no second unique id index on any level")
                .isEqualTo(before.stream().map(Idx::index).sorted().toList());
            int uniques = asSuperuser(su -> PgCatalogProbes.constraintCountByType(su, "nexus", key.table(), "u"));
            assertThat(uniques)
                .as("no UNIQUE constraint stacked beside the primary key").isZero();
        } finally {
            asOwner(ctx -> {
                ctx.alterTable(table).dropConstraintIfExists(DSL.name("p41_fixture_taxonomy_centroids_cid_pk")).execute();
                return ctx.alterTable(table).add(DSL.constraint(DSL.name("taxonomy_centroids_pk")).primaryKey(oldPkColumns)).execute();
            });
        }
    }
}
