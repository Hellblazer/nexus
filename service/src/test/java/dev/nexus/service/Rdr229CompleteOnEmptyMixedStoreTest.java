// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.datamove.RenameReadiness.Missing;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.SQLDialect;
import org.jooq.Table;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.Test;

import java.sql.Connection;
import java.sql.DriverManager;
import java.time.Duration;
import java.time.OffsetDateTime;
import java.util.List;

/**
 * RDR-229 P4.0 option C (nexus-p2m1x.34), review r1 item 6: a MIXED store through the whole chain. Some stamp tables hold rows (chunks, the registry and the
 * canary ring) and the others are empty, which is what an install that has been used a little looks like at the boot that carries the step. The step
 * completes the moves over the empty tables and leaves the rest to the worker; the worker stamps the rest and completes them; the next boot's walk then
 * applies the P3.5b changesets, gate 3 latches and the readiness goes to none, and the rename is the one-row path.
 *
 * <p>The cluster's default is the step OFF, so the first walk leaves every stamp move open and skips P3.5b, as the walk of an engine that predates the step
 * would. The test seeds the store, then runs the step by hand as the migrating role with the setting on, exactly what {@code vectors-087-2} does in a walk.
 * The step is NOT run twice: nothing completes a move the step left open but the worker.
 */
class Rdr229CompleteOnEmptyMixedStoreTest {

    private static final Table<?> MOVES = DSL.table(DSL.name("nexus", "data_moves"));
    private static final Field<String> LABEL = DSL.field(DSL.name("label"), String.class);
    private static final Field<OffsetDateTime> COMPLETED_AT = DSL.field(DSL.name("completed_at"), OffsetDateTime.class);

    private static String coll(String owner, int version) {
        return "knowledge__" + owner + "__minilm-l6-v2-384__v" + version;
    }

    @Test
    void aStoreWithRowsInSomeStampTables_completesTheEmptyOnesInTheStep_theWorkerTheRest_andTheNextBootLatchesGate3() throws Exception {
        try (var engine = new Rdr229RenameEngine().workerAtBoot(false)) {
            engine.boot();
            String tenant = "coe-mixed";
            String token = engine.newTenant(tenant);
            String first = coll("coemixed", 1);
            engine.su(ctx -> {
                Rdr229RenameSeeds.chunksAndRing(ctx, tenant, first);
                return null;
            });
            assertThat(engine.appliedChangesets()).as("the first walk ran with the step off: P3.5b waits for the stamp moves")
                .doesNotContainAnyElementsOf(List.of("vectors-078-8", "vectors-084-1"));

            // the step, as vectors-087-2 runs it in a walk, with the setting on
            List<String> labels = engine.su(ctx -> ctx.select(LABEL).from(MOVES).where(LABEL.like("rdr229-stamp-%")).orderBy(LABEL).fetch(LABEL));
            assertThat(labels.size()).as("non-vacuity: the stamp moves").isGreaterThanOrEqualTo(15);
            int completedByTheStep = 0;
            try (Connection c = DriverManager.getConnection(engine.pg.getJdbcUrl(), DmlUtilsTestFixtures.ADMIN, DmlUtilsTestFixtures.ADMIN_PASSWORD)) {
                c.setAutoCommit(true);
                DSLContext ctx = DSL.using(c, SQLDialect.POSTGRES);
                ctx.select(DSL.function("set_config", SQLDataType.VARCHAR, DSL.inline("nexus.complete_move_on_empty"), DSL.inline("on"), DSL.inline(false))).fetch();
                for (String label : labels) {
                    if (Boolean.TRUE.equals(ctx.select(DSL.function(DSL.name("nexus", "data_move_complete_on_empty"), SQLDataType.BOOLEAN, DSL.val(label))).fetchOne(0, Boolean.class))) {
                        completedByTheStep++;
                    }
                }
            }
            assertThat(completedByTheStep).as("non-vacuity: the step completed the moves over the empty tables").isGreaterThanOrEqualTo(8).isLessThan(labels.size());
            for (String label : List.of("rdr229-stamp-chunks", "rdr229-stamp-canary_query_ring", "rdr229-stamp-catalog_collections")) {
                assertThat(engine.moveCompleted(label)).as(label + " has rows: the step leaves it to the worker").isFalse();
            }
            assertThat(engine.moveCompleted("rdr229-stamp-topics")).as("an empty table's move completed in the step").isTrue();
            assertThat(engine.completion().gate1()).as("gate 1 does not hold while three stamp moves are open").isFalse();

            // the worker stamps what the step left and completes the three moves
            engine.startWorker();
            assertThat(Rdr229RenameEngine.await(Duration.ofMinutes(3),
                () -> engine.su(ctx -> ctx.fetchCount(MOVES, LABEL.like("rdr229-stamp-%").and(COMPLETED_AT.isNull()))) == 0))
                .as("every stamp move is complete: the step's and the worker's").isTrue();

            // the next boot: the walk applies P3.5b and gate 3 latches
            engine.workerAtBoot(true);
            engine.restart();
            assertThat(engine.appliedChangesets()).as("the restart's walk applied the P3.5b changesets")
                .contains("vectors-078-8", "vectors-084-1", "vectors-084-2", "vectors-084-3");
            assertThat(Rdr229RenameEngine.await(Rdr229RenameRestartPrecondition.LATCH_WAIT,
                () -> engine.completion().gate3Latched() && engine.readiness().filter(Missing.NONE::equals).isPresent()))
                .as("gate 3 latched and the drop move done [" + engine.completion().gate3Why() + "; readiness "
                    + engine.readiness().map(Object::toString).orElse("?") + "]").isTrue();
            String second = coll("coemixed2", 1);
            engine.su(ctx -> {
                Rdr229RenameSeeds.chunksAndRing(ctx, tenant, second);
                return null;
            });
            long id = engine.su(ctx -> Rdr229RenameChecks.registryId(ctx, tenant, second));
            var renamed = engine.rename(token, second, coll("coemixed2", 2));
            assertThat(renamed.status()).as("the rename is the one-row path: " + renamed).isEqualTo(200);
            assertThat(engine.body(renamed).path("ids_stable").asBoolean(false)).as("the id survived").isTrue();
            assertThat(engine.<Long>su(ctx -> Rdr229RenameChecks.registryId(ctx, tenant, coll("coemixed2", 2)))).isEqualTo(id);
        }
    }
}
