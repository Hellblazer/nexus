// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.DmlUtilsTestFixtures;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.db.AdminConnection;
import dev.nexus.service.db.DmlUtilsInstaller;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.time.Duration;
import java.time.OffsetDateTime;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * RDR-229 P4.1 step 5, Phase F (nexus-p2m1x.35; bob's check on F, 2026-12-06): nothing re-runs the drop move's {@code on_complete} after the name-lookup functions changeset has
 * rewritten the bodies it wrote. The drop move is the REAL one: registered by {@link P41DropMove#registerIfAbsent}, completed by the production {@link DataMoveWorker} and
 * {@link VerifyingFinisher} (the completion transaction runs {@code on_complete} once, under {@code UPDATE ... WHERE completed_at IS NULL}), and the next boot of the real changelog tree applies
 * {@code rdr229-p41-step5-name-lookup-functions}. Then every path an engine has to the move is walked: more worker cycles on a fresh worker (the restart path), the registering INSERT again
 * ({@code ON CONFLICT DO NOTHING}), more boots. None of them changes a function body, and the row's {@code completed_at} stays what it was.
 *
 * <p>The control makes the comparison able to fail: running one function's block of the real {@code on_complete} text (the way a re-run would) puts the old body back, and the same snapshot
 * comparison sees it.
 */
class Rdr229P41Step5NameLookupSurvivesDropMoveIntegrationTest {

    private static final String VERSION = "9.9.9-p41-name-lookup";
    private static final String WORKER = "p41-name-lookup-worker-test";

    private final DataMoveFailureIntegrationTest.MutableClock clock = new DataMoveFailureIntegrationTest.MutableClock();
    private PostgreSQLContainer<?> pg;
    private Connection su;
    private DSLContext ctx;
    private AdminConnection admin;
    private DataMoveWorker worker;

    @BeforeEach
    void boot() throws Exception {
        pg = BootedSchema.startContainer();
        su = pg.createConnection("");
        Rdr229PostDropSchemaFixture.bootPreDropStore(su);
        ctx = DSL.using(su, SQLDialect.POSTGRES);
        admin = new AdminConnection(su.getMetaData().getURL(), DmlUtilsTestFixtures.ADMIN, DmlUtilsTestFixtures.ADMIN_PASSWORD);
        PgContainerHelper.setCompleteOnEmpty(su, true);
        assertThat(P41DropMove.registerIfAbsent(ctx, VERSION)).as("the drop move's row is registered").isTrue();
    }

    @AfterEach
    void stop() throws Exception {
        if (worker != null) worker.close();
        if (su != null) su.close();
        if (pg != null) pg.stop();
    }

    private DataMoveWorker newWorker() {
        if (worker != null) worker.close();
        worker = new DataMoveWorker(admin, new DmlUtilsInstaller(true), new DataMoveWorker.Settings(Duration.ofMillis(50), Duration.ofMillis(10), 0),
            WORKER, clock, new MoveStates(clock), new DataMoveFailureHandler(admin, WORKER, clock), new VerifyingFinisher(new P41DropPass.Builds(true, true)), true);
        return worker;
    }

    private OffsetDateTime completedAt() {
        return ctx.select(DATA_MOVES.COMPLETED_AT).from(DATA_MOVES).where(DATA_MOVES.LABEL.eq(P41DropMove.LABEL)).fetchOne(DATA_MOVES.COMPLETED_AT);
    }

    private void assertSame(Map<String, Step5RoutineSnapshot.Routine> expected, String why) {
        var now = Step5RoutineSnapshot.of(ctx, "nexus");
        assertThat(now.keySet()).as("%s: the same functions", why).isEqualTo(expected.keySet());
        for (var e : now.entrySet()) {
            assertThat(e.getValue()).as("%s: %s", why, e.getKey()).isEqualTo(expected.get(e.getKey()));
        }
    }

    @Test
    void nothingThatRunsAfterTheFunctionsChangesetPutsTheOnCompleteBodiesBack() throws Exception {
        newWorker().runCycle();
        OffsetDateTime done = completedAt();
        assertThat(done).as("the real worker completed the real move, and its on_complete ran in that transaction").isNotNull();
        var onComplete = Step5RoutineSnapshot.of(ctx, "nexus");
        String probe = "taxonomy_coverage_counts_384";
        String oldBody = onComplete.values().stream().filter(r -> r.identity().startsWith(probe + "(")).findFirst().orElseThrow().src();
        assertThat(oldBody).as("non-vacuity: the on_complete's body has no live-first clause").doesNotContain("superseded_by_id IS NULL) DESC");

        P41Step5Support.migrate(su);
        var mine = Step5RoutineSnapshot.of(ctx, "nexus");
        assertThat(mine.values().stream().filter(r -> r.identity().startsWith(probe + "(")).findFirst().orElseThrow().src())
            .as("the boot after the move completed applied the functions changeset").contains("superseded_by_id IS NULL) DESC").isNotEqualTo(oldBody);

        // the paths an engine has to the move: a restarted worker, the registering INSERT, more boots
        for (int cycle = 0; cycle < 3; cycle++) {
            clock.advance(Duration.ofHours(1));
            newWorker().runCycle();
        }
        assertThat(P41DropMove.registerIfAbsent(ctx, VERSION)).as("registration is ON CONFLICT DO NOTHING").isFalse();
        P41Step5Support.migrate(su);
        P41Step5Support.migrate(su);
        assertThat(completedAt()).as("the row stayed complete, untouched").isEqualTo(done);
        assertSame(mine, "after restarted workers, the registering INSERT and two more boots, no function changed");

        // the control: a re-run of the on_complete text for the probe function would put its old body back, and the same comparison sees it
        Matcher block = Pattern.compile("(?is)create or replace function nexus\\." + probe + "\\(.*?\\$function\\$;").matcher(P41DropMove.onComplete());
        assertThat(block.find()).as("the probe's block is in the real on_complete").isTrue();
        MoveSql.runOnComplete(su, block.group());
        assertThat(Step5RoutineSnapshot.of(ctx, "nexus").values().stream().filter(r -> r.identity().startsWith(probe + "(")).findFirst().orElseThrow().src())
            .as("control: re-running the on_complete's block restores the old body").isEqualTo(oldBody);
    }
}
