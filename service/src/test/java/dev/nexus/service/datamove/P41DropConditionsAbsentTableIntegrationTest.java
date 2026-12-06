// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgContainerHelper;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;

import java.sql.Connection;
import java.util.ArrayList;
import java.util.List;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35, fix round 1, review finding on the absent-table skip): the CHECK conditions of the drop pass skip a missing table only
 * for the retired aspect queue ({@link P41DropConditions#RETIRED_TABLE}). Any other table that is missing is a refusal that names it, never a pass:
 * a read that cannot be answered is a refusal. The store here is empty (no table of the schema exists), so every table of the two lists is missing.
 */
class P41DropConditionsAbsentTableIntegrationTest {

    @Test
    void aMissingTableOtherThanTheRetiredQueueIsARefusal_theRetiredQueueIsSkipped() throws Exception {
        try (var pg = PgContainerHelper.startEmptyDatabase(); Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            List<P41DropPass.Refusal> out = new ArrayList<>();
            P41DropConditions.p31Checks(ctx, out);
            P41DropConditions.idnnChecks(ctx, out);

            assertThat(out).as("non-vacuity: both conditions refuse on a store with no tables").hasSize(2);
            for (var refusal : out) {
                assertThat(refusal.detail()).as("%s names a missing table that is not the retired queue", refusal.cause())
                    .contains("chunks").contains("(table absent)");
                assertThat(refusal.detail()).as("%s skips the retired queue", refusal.cause()).doesNotContain("aspect_extraction_queue");
            }
        }
    }
}
