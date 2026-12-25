// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.DmlUtilsTestFixtures;
import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.db.AdminConnection;
import dev.nexus.service.db.DmlUtilsInstaller;
import dev.nexus.service.db.SchemaMigrator;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;

import java.sql.Connection;
import java.time.Duration;

/**
 * nexus-e2mid, as {@link NameKeyDropMoveAutovacuumIntegrationTest} does for P3.7's drop: P4.1's drop move takes ACCESS EXCLUSIVE on the chunks tree under
 * the same 700 ms lock bound, so an autovacuum of a leaf must not be a strike for it either. The REAL row ({@link P41DropMove#registerIfAbsent}) with the
 * REAL {@code on_complete}, on the pre-drop store, run by the production worker of an engine that declares stage B, behind a real autovacuum worker.
 */
class P41DropMoveAutovacuumIntegrationTest {

    private static final String WORKER = "p41-autovacuum-worker-test";

    private final DataMoveFailureIntegrationTest.MutableClock clock = new DataMoveFailureIntegrationTest.MutableClock();

    private void cycle(DataMoveWorker w, DSLContext ctx) {
        clock.advance(MoveRetryPolicy.backoff(DataMoveRegistry.reload(ctx, P41DropMove.LABEL).orElseThrow()).plusSeconds(1));
        w.runCycle();
    }

    @Test
    void anAutovacuumOnALeaf_isNeverAStrike_andTheDropCompletesOnceItIsGone() throws Exception {
        try (StoreClones stores = StoreClones.boot(Rdr229PostDropSchemaFixture::bootPreDropStore)) {
            Connection su = stores.copy();
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            var admin = new AdminConnection(su.getMetaData().getURL(), DmlUtilsTestFixtures.ADMIN, DmlUtilsTestFixtures.ADMIN_PASSWORD);
            var installer = new DmlUtilsInstaller(true);   // the registry has a row, so the walk is a real one and needs the libraries
            var pool = new HikariConfig();
            pool.setJdbcUrl(su.getMetaData().getURL());
            pool.setUsername(DmlUtilsTestFixtures.ADMIN);
            pool.setPassword(DmlUtilsTestFixtures.ADMIN_PASSWORD);
            pool.setMaximumPoolSize(1);
            try (var ds = new HikariDataSource(pool)) {
                SchemaMigrator.migrate(ds, installer);
            }
            String leaf = AutovacuumTestSupport.deadTuplesInOneLeaf(su, "p41-av-bulk", "p41");
            assertThat(P41DropMove.registerIfAbsent(ctx, "9.9.9-p41-av")).isTrue();
            assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection")).as("non-vacuity: the store is pre-drop").isTrue();
            try {
                AutovacuumTestSupport.crawlingAutovacuum(su, leaf);
                try (var w = new DataMoveWorker(admin, installer,
                        new DataMoveWorker.Settings(Duration.ofMillis(50), Duration.ofMillis(10), 0), WORKER, clock, new MoveStates(clock),
                        new DataMoveFailureHandler(admin, WORKER, clock), new VerifyingFinisher(new P41DropPass.Builds(true, true)), true)) {
                    w.runCycle();
                    for (int i = 0; i < 4; i++) {
                        cycle(w, ctx);
                    }

                    var row = ctx.select(DATA_MOVES.TRANSIENT_RETRIES, DATA_MOVES.COMPLETED_AT, DATA_MOVES.FAILED_AT, DATA_MOVES.LAST_TRANSIENT)
                        .from(DATA_MOVES).where(DATA_MOVES.LABEL.eq(P41DropMove.LABEL)).fetchOne();
                    assertThat(AutovacuumTestSupport.autovacuumPidsOn(su, leaf)).as("non-vacuity: an autovacuum worker still holds the leaf").isNotEmpty();
                    assertThat(row.get(DATA_MOVES.COMPLETED_AT)).as("the drop has not completed behind it").isNull();
                    assertThat(row.get(DATA_MOVES.FAILED_AT)).isNull();
                    assertThat(row.get(DATA_MOVES.TRANSIENT_RETRIES)).as("non-vacuity: five attempts each failed (%s)", row.get(DATA_MOVES.LAST_TRANSIENT))
                        .isEqualTo(5);
                    assertThat(w.states().state(P41DropMove.LABEL).orElseThrow().needsOperator()).as("behind autovacuum alone: no page").isFalse();
                    var move = DataMoveRegistry.reload(ctx, P41DropMove.LABEL).orElseThrow();
                    assertThat(MoveRetryPolicy.lastWasAutovacuum(move)).as("the row says the last failure was autovacuum's").isTrue();
                    assertThat(MoveRetryPolicy.backoff(move)).isEqualTo(MoveRetryPolicy.AUTOVACUUM_RETRY);

                    AutovacuumTestSupport.cancelCrawl(su);
                    assertThat(AutovacuumTestSupport.autovacuumPidsOn(su, leaf)).isEmpty();
                    cycle(w, ctx);

                    var done = ctx.select(DATA_MOVES.COMPLETED_AT, DATA_MOVES.LAST_TRANSIENT)
                        .from(DATA_MOVES).where(DATA_MOVES.LABEL.eq(P41DropMove.LABEL)).fetchOne();
                    assertThat(done.get(DATA_MOVES.COMPLETED_AT)).as("completes on the next attempt (%s)", done.get(DATA_MOVES.LAST_TRANSIENT)).isNotNull();
                    assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection")).as("the real on_complete dropped the name column").isFalse();
                }
            } finally {
                AutovacuumTestSupport.restore(su);
                stores.dropCopies();
            }
        }
    }
}
