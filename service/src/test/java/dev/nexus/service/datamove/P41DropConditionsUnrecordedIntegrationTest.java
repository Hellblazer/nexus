// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgContainerHelper;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.Test;

import java.sql.Connection;
import java.util.List;
import java.util.Set;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35, fix round 1, critique observation): {@link P41DropConditions#unrecorded} agrees with {@code CompletionCheck.unapplied}
 * on what "applied" means: a {@code databasechangelog} row of exectype EXECUTED, RERAN or MARK_RAN. MARK_RAN counts, because Phase E's per-table changeset
 * skips (and records the skip) for a table that does not exist; any other exectype (FAILED, SKIPPED) is a changeset that did not apply, and a row that
 * exists for it must not satisfy the drop pass's P3.5b-changesets condition. The journal table here is the two columns the query reads, in a database of
 * its own (the engine's own Liquibase table is {@code public.databasechangelog}).
 */
class P41DropConditionsUnrecordedIntegrationTest {

    @Test
    void aRowCountsAsRecordedOnlyWhenItsExectypeIsExecutedReranOrMarkRan() throws Exception {
        try (var pg = PgContainerHelper.startEmptyDatabase(); Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            ctx.createTable(DSL.name("public", "databasechangelog")).column(DSL.name("id"), SQLDataType.VARCHAR).column(DSL.name("exectype"), SQLDataType.VARCHAR).execute();
            var table = DSL.table(DSL.name("public", "databasechangelog"));
            for (String[] row : new String[][] {{"cs-executed", "EXECUTED"}, {"cs-reran", "RERAN"}, {"cs-mark-ran", "MARK_RAN"},
                {"cs-failed", "FAILED"}, {"cs-skipped", "SKIPPED"}}) {
                ctx.insertInto(table, DSL.field(DSL.name("id")), DSL.field(DSL.name("exectype"))).values(row[0], row[1]).execute();
            }
            Set<String> asked = Set.of("cs-executed", "cs-reran", "cs-mark-ran", "cs-failed", "cs-skipped", "cs-absent");
            assertThat(P41DropConditions.unrecorded(ctx, asked))
                .as("EXECUTED, RERAN and MARK_RAN are applied; FAILED, SKIPPED and a missing row are not")
                .isEqualTo(List.of("cs-absent", "cs-failed", "cs-skipped"));
        }
    }
}
