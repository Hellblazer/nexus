// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.DmlUtilsTestFixtures;
import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.db.AdminConnection;
import dev.nexus.service.db.DmlUtilsInstaller;
import org.jooq.DSLContext;
import org.jooq.Record;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.sql.Connection;
import java.sql.SQLException;
import java.time.Duration;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35, fix round 2, confirm 54310 S1): the drop move's stage-B condition is enforced where the row runs, in the SQL the row
 * carries, not only when a pass registers it. Once the row exists, any engine's worker runs its {@code on_complete}: an engine rolled back after the
 * registration, an older engine of a mixed fleet, an engine whose build constants say stage B is absent. An {@code INSERT} by an administrator makes the
 * row with no pass at all. {@code p41-drop-on-complete.sql} therefore refuses (55P03, the class the move's other prerequisites use: the row stays open
 * and the stage-B engine's worker completes it) unless the transaction carries {@code nexus.p41_drop_builds = 'on'}, which only a worker built with both
 * {@link P41DropPass.Builds} facts sets, and only for this move.
 *
 * <p>The row is inserted directly ({@link P41DropMove#registerIfAbsent}, which no pass called) on the pre-drop store, and the production
 * {@link DataMoveWorker} and {@link DataMoveFailureHandler} run it on a fixed clock. Every refusal leaves the name columns in place and writes no
 * {@code failed_at}.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class P41DropMoveBuildsThroughWorkerIntegrationTest {

    private static final String VERSION = "9.9.9-p41-builds";
    private static final String WORKER = "p41-builds-worker-test";

    private DataMoveFailureIntegrationTest.MutableClock clock;   // a new one per test: the class's instance outlives a test
    private StoreClones stores;
    private Connection su;
    private DSLContext ctx;
    private AdminConnection admin;
    private DataMoveWorker worker;

    @BeforeAll
    void bootTemplate() throws Exception {
        stores = StoreClones.boot(Rdr229PostDropSchemaFixture::bootPreDropStore);
    }

    @BeforeEach
    void copy() throws Exception {
        clock = new DataMoveFailureIntegrationTest.MutableClock();
        su = stores.copy();
        ctx = DSL.using(su, SQLDialect.POSTGRES);
        admin = new AdminConnection(su.getMetaData().getURL(), DmlUtilsTestFixtures.ADMIN, DmlUtilsTestFixtures.ADMIN_PASSWORD);
        PgContainerHelper.setCompleteOnEmpty(su, true);   // the driving registry is empty: the move finishes on empty, which the test container has OFF
        assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection")).as("non-vacuity: the store is pre-drop").isTrue();
        assertThat(P41DropMove.registerIfAbsent(ctx, VERSION)).as("the row is inserted with no pass and no worker that declared its builds").isTrue();
    }

    @AfterEach
    void stop() throws Exception {
        if (worker != null) {
            worker.close();
            worker = null;
        }
        if (stores != null) {
            stores.dropCopies();
        }
    }

    @AfterAll
    void stopTemplate() throws Exception {
        if (stores != null) {
            stores.close();
        }
    }

    private DataMoveWorker workerOf(VerifyingFinisher finisher) {
        worker = new DataMoveWorker(admin, new DmlUtilsInstaller(true), new DataMoveWorker.Settings(Duration.ofMillis(50), Duration.ofMillis(10), 0),
            WORKER, clock, new MoveStates(clock), new DataMoveFailureHandler(admin, WORKER, clock), finisher, true);
        return worker;
    }

    private Record row() {
        return ctx.select(DATA_MOVES.FAILED_AT, DATA_MOVES.FAILURE, DATA_MOVES.TRANSIENT_RETRIES, DATA_MOVES.COMPLETED_AT, DATA_MOVES.LAST_TRANSIENT)
            .from(DATA_MOVES).where(DATA_MOVES.LABEL.eq(P41DropMove.LABEL)).fetchOne();
    }

    /** The worker an engine without stage B's builds runs: it never declares them, so the row's own SQL refuses. */
    @Test
    void aWorkerThatDeclaresNoBuilds_isRefusedByTheRowsOwnSql_retriesAndFlagsTheMove_andDropsNothing() throws Exception {
        var w = workerOf(new VerifyingFinisher());
        for (int failure = 1; failure <= 3; failure++) {
            w.runCycle();
            Record r = row();
            assertThat(r.get(DATA_MOVES.COMPLETED_AT)).as("failure %d: the move is open", failure).isNull();
            assertThat(r.get(DATA_MOVES.FAILED_AT)).as("failure %d: never failed (failure: %s)", failure, r.get(DATA_MOVES.FAILURE)).isNull();
            assertThat(r.get(DATA_MOVES.TRANSIENT_RETRIES)).isEqualTo(failure);
            assertThat(r.get(DATA_MOVES.LAST_TRANSIENT)).as("the recorded error says what is missing").contains("stage B").contains("55P03");
            assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection")).as("failure %d: the name column is still there", failure).isTrue();
            if (failure < 3) {
                clock.advance(MoveRetryPolicy.backoff(failure));
            }
        }
        var state = w.states().state(P41DropMove.LABEL).orElseThrow();
        assertThat(state.needsOperator()).as("the third on_complete 55P03 flags the move for an operator").isTrue();
        assertThat(state.reason()).contains("stage B");
        assertThat(state.boundMs()).as("a refusal the move's own text raised waited on no lock and missed no bound: the page names none (it said 700 ms)")
            .isEqualTo(FailureHandler.PageInfo.NO_BOUND);

        // The handover (review 0d32958a77 S5): the same row, after three refusals and the flag, goes to a worker whose build declares both facts, and
        // that worker completes it. A flag is an operator's page, not a lock: nothing in the row stops the stage-B engine that takes it.
        w.close();
        clock.advance(Duration.ofHours(1));
        var stageB = workerOf(new VerifyingFinisher(new P41DropPass.Builds(true, true)));
        stageB.runCycle();
        Record done = row();
        assertThat(done.get(DATA_MOVES.COMPLETED_AT)).as("the declaring worker completes the row (failure: %s, transient: %s)",
            done.get(DATA_MOVES.FAILURE), done.get(DATA_MOVES.LAST_TRANSIENT)).isNotNull();
        assertThat(done.get(DATA_MOVES.FAILED_AT)).isNull();
        assertThat(done.get(DATA_MOVES.TRANSIENT_RETRIES)).as("completion resets the retry count").isIn(0, null);
        assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection")).as("the drop ran").isFalse();
    }

    /**
     * {@code current_setting} reads the defaults of a role and of a database as well as a {@code set_config}: {@code ALTER ROLE ... SET} on the role the worker connects
     * as (or {@code ALTER DATABASE}) would open the gate to a worker that never declared anything, an older engine's included (review 54471 (d)). The value the gate wants
     * is {@code on:} and the pid of the evaluating session, which a default cannot name. A worker without the grant is refused whatever the defaults say, and a declaring
     * worker still completes the row.
     */
    @Test
    void aRoleOrDatabaseDefaultOfTheSettingDoesNotOpenTheGate() throws Exception {
        // a role's settings belong to the cluster, which the other tests share: the role default is reset before the copy goes
        try {
            PgContainerHelper.runSuperuserTestChangelog(su, "db/changelog-test/db.changelog-test-p41-builds-defaults.xml", "databasechangelog_test_p41_builds_defaults",
                java.util.Map.of());
            try (Connection fresh = java.sql.DriverManager.getConnection(su.getMetaData().getURL(), DmlUtilsTestFixtures.ADMIN, DmlUtilsTestFixtures.ADMIN_PASSWORD)) {
                assertThat(settingOn(DSL.using(fresh, SQLDialect.POSTGRES))).as("non-vacuity: a new session of the worker's role reads the default as set").isEqualTo("on");
            }
            var w = workerOf(new VerifyingFinisher());
            w.runCycle();
            Record r = row();
            assertThat(r.get(DATA_MOVES.COMPLETED_AT)).as("a worker that never declared its builds does not complete the row (failure: %s)", r.get(DATA_MOVES.FAILURE)).isNull();
            assertThat(r.get(DATA_MOVES.LAST_TRANSIENT)).as("it is refused by the row's own gate").contains("stage B").contains("55P03");
            assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection")).as("nothing was dropped").isTrue();

            w.close();
            clock.advance(Duration.ofHours(1));
            var stageB = workerOf(new VerifyingFinisher(new P41DropPass.Builds(true, true)));
            stageB.runCycle();
            assertThat(row().get(DATA_MOVES.COMPLETED_AT)).as("a worker that declares both facts completes it with the defaults in place").isNotNull();
        } finally {
            PgContainerHelper.runSuperuserTestChangelog(su, "db/changelog-test/db.changelog-test-p41-builds-defaults-reset.xml",
                "databasechangelog_test_p41_builds_defaults_reset", java.util.Map.of());
        }
    }

    /** What an older engine's worker does with the same row, at the SQL: there is no setting, so the text refuses by itself. */
    @Test
    void theOnCompleteTextRefusesOnItsOwn_andDropsNothing() throws Exception {
        assertThat(onCompleteSqlState()).as("no nexus.p41_drop_builds in the transaction").isEqualTo("55P03");
        assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection")).isTrue();
    }


    /** The worker of an engine that carries stage B and the B3 requirements declares both, and the same row completes. */
    @Test
    void aWorkerThatDeclaresBothBuilds_runsTheRow_andDropsTheColumns() throws Exception {
        var w = workerOf(new VerifyingFinisher(new P41DropPass.Builds(true, true)));

        w.runCycle();

        Record r = row();
        assertThat(r.get(DATA_MOVES.COMPLETED_AT)).as("completed (failure: %s, transient: %s)", r.get(DATA_MOVES.FAILURE), r.get(DATA_MOVES.LAST_TRANSIENT)).isNotNull();
        assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection")).as("the real on_complete dropped the name column").isFalse();
    }

    /** Either fact alone is not enough: an engine with the name path retired but no B3 requirements, or the reverse, is not a stage-B engine. */
    @Test
    void aWorkerThatDeclaresOnlyOneBuild_isRefused() throws Exception {
        for (var builds : java.util.List.of(new P41DropPass.Builds(true, false), new P41DropPass.Builds(false, true))) {
            var w = workerOf(new VerifyingFinisher(builds));
            w.runCycle();
            Record r = row();
            assertThat(r.get(DATA_MOVES.COMPLETED_AT)).as("%s: the move is open", builds).isNull();
            assertThat(r.get(DATA_MOVES.LAST_TRANSIENT)).as("%s", builds).contains("stage B");
            assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection")).as("%s: the column is still there", builds).isTrue();
            w.close();
            clock.advance(Duration.ofHours(1));   // past any backoff: the next worker's attempt is made
        }
    }

    /**
     * The setting is the worker's, for one transaction: a session of an operator, and the next move, never carry it. Read on the SESSION that ran the
     * transaction (review 0d32958a77 S3: another session reads nothing whatever the flag, so it could not tell is_local=true from false): the grant is
     * made and the setting read inside the transaction, and again on the same connection once it has committed.
     */
    @Test
    void theSettingEndsWithTheTransactionOnTheSessionThatRanIt() throws Exception {
        DataMove move = DataMoveRegistry.reload(ctx, P41DropMove.LABEL).orElseThrow();
        try (Connection session = stores.sessionOf(su)) {
            DSLContext s = DSL.using(session, SQLDialect.POSTGRES);
            String[] inside = new String[2];
            s.transaction(cfg -> {
                P41DropBuilds.grant(cfg.dsl(), move, new P41DropPass.Builds(true, true));
                inside[0] = settingOn(cfg.dsl());
                inside[1] = "on:" + cfg.dsl().select(DSL.function("pg_backend_pid", Integer.class)).fetchOne(0, Integer.class);
            });
            assertThat(inside[0]).as("non-vacuity: the grant set it inside the transaction, to on: and this session's backend pid").isEqualTo(inside[1]);
            assertThat(settingOn(s)).as("the same session, once the transaction has committed: the value ended with it").isNotEqualTo(inside[1]);
        }
    }

    private static String settingOn(DSLContext c) {
        return c.select(DSL.function("current_setting", String.class, DSL.val(P41DropBuilds.SETTING), DSL.inline(true))).fetchOne(0, String.class);
    }

    private String onCompleteSqlState() {
        try {
            MoveSql.runOnComplete(su, P41DropMove.onComplete());
            return null;
        } catch (SQLException e) {
            return e.getSQLState();
        }
    }
}
