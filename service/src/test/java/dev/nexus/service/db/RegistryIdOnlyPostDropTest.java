// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PostDropWriterEnv;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.Test;

/**
 * RDR-229 P4.1 A3b (nexus-p2m1x.35): {@link RegistryIdOnly#now} on POST5 as it is, the registry's {@code superseded_by} gone. The column's absence
 * alone answers true (the fixture's store has no latch row, and needs none): a store that lost the column is never read or written by it. A true is kept
 * per database: it stays true when the column comes back.
 */
class RegistryIdOnlyPostDropTest {

    @Test
    void whenTheColumnIsGoneTheAnswerIsIdOnly_whateverTheLatchRow() throws Exception {
        RegistryIdOnly.forgetForTests();
        try (PostDropWriterEnv world = PostDropWriterEnv.startBare()) {
            Boolean latchRow = world.su(ctx -> ctx.fetchExists(DSL.table(DSL.name("nexus", "rdr229_gate_latch"))));
            assertThat(latchRow).as("the fixture shapes the store with no latch row").isFalse();
            assertThat(world.scope.withTenant("a3b-idonly", RegistryIdOnly::now)).isTrue();
            // and a live registry row is written and read by id alone
            long id = world.registry("a3b-idonly", "knowledge__a3bidonly__minilm-l6-v2-384__v1", "idonly-owner");
            Long successor = world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)).fetchOne(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID));
            assertThat(successor).isNull();

            // the true is cached: a column that comes back (a stand-in, as PostDropWriterEnv#start adds one) does not turn it false
            world.su(ctx -> ctx.alterTable(CATALOG_COLLECTIONS).addColumn(DSL.field(DSL.name("superseded_by"), SQLDataType.VARCHAR)).execute());
            assertThat(world.scope.withTenant("a3b-idonly", RegistryIdOnly::now)).as("a true stays true once read").isTrue();
        }
    }
}
