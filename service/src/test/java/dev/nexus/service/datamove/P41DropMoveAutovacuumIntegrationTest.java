// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;
import static org.assertj.core.api.Assertions.assertThat;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.DmlUtilsTestFixtures;
import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.db.AdminConnection;
import dev.nexus.service.db.DmlUtilsInstaller;
import dev.nexus.service.db.SchemaMigrator;
import org.jooq.DSLContext;
import org.jooq.Record;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;

import java.sql.Connection;
import java.time.Duration;

/**
 * nexus-e2mid, as {@link NameKeyDropMoveAutovacuumIntegrationTest} does for P3.7's drop: P4.1's drop move takes ACCESS EXCLUSIVE on the chunks tree and
 * three child tables under the same 700 ms lock bound, so an autovacuum of one of them must not be a strike, and a reader or a writer there must be one.
 * The REAL row ({@link P41DropMove#registerIfAbsent}) with the REAL {@code on_complete}, on the pre-drop store, run by the production worker of an
 * engine that declares stage B, behind a real autovacuum worker.
 */
class P41DropMoveAutovacuumIntegrationTest {

    private static final String WORKER = "p41-autovacuum-worker-test";

    private final DataMoveFailureIntegrationTest.MutableClock clock = new DataMoveFailureIntegrationTest.MutableClock();

    /** A copy of the pre-drop store, its production worker (an engine that declares stage B) and the registered row. */
    private record Drop(StoreClones stores, Connection su, DSLContext ctx, DataMoveWorker worker) {

        Record row() {
            return ctx.select(DATA_MOVES.TRANSIENT_RETRIES, DATA_MOVES.COMPLETED_AT, DATA_MOVES.FAILED_AT, DATA_MOVES.LAST_TRANSIENT)
                .from(DATA_MOVES).where(DATA_MOVES.LABEL.eq(P41DropMove.LABEL)).fetchOne();
        }

        boolean needsOperator() {
            return worker.states().state(P41DropMove.LABEL).orElseThrow().needsOperator();
        }

        boolean lastWasAutovacuum() {
            return MoveRetryPolicy.lastWasAutovacuum(DataMoveRegistry.reload(ctx, P41DropMove.LABEL).orElseThrow());
        }
    }

    /** Makes the dead tuples and returns the relation they are in. */
    @FunctionalInterface
    private interface Seed {
        String on(Connection su) throws Exception;
    }

    @FunctionalInterface
    private interface Body {
        void run(Drop drop, String relation) throws Exception;
    }

    private void onAPreDropStore(Seed seed, Body body) throws Exception {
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
            try {
                String relation = seed.on(su);
                assertThat(P41DropMove.registerIfAbsent(ctx, "9.9.9-p41-av")).isTrue();
                assertThat(PgCatalogProbes.columnExists(ctx, "nexus", "chunks", "collection")).as("non-vacuity: the store is pre-drop").isTrue();
                try (var w = new DataMoveWorker(admin, installer,
                        new DataMoveWorker.Settings(Duration.ofMillis(50), Duration.ofMillis(10), 0), WORKER, clock, new MoveStates(clock),
                        new DataMoveFailureHandler(admin, WORKER, clock), new VerifyingFinisher(new P41DropPass.Builds(true, true)), true)) {
                    body.run(new Drop(stores, su, ctx, w), relation);
                }
            } finally {
                AutovacuumTestSupport.restore(su);
                stores.dropCopies();
            }
        }
    }

    private void cycle(Drop d) {
        clock.advance(MoveRetryPolicy.backoff(DataMoveRegistry.reload(d.ctx(), P41DropMove.LABEL).orElseThrow()).plusSeconds(1));
        d.worker().runCycle();
    }

    private void attempts(Drop d, int count) {
        d.worker().runCycle();
        for (int i = 1; i < count; i++) {
            cycle(d);
        }
    }

    private static void assertThreeStrikes(Drop d) {
        var row = d.row();
        assertThat(row.get(DATA_MOVES.TRANSIENT_RETRIES)).as("three attempts each failed (%s)", row.get(DATA_MOVES.LAST_TRANSIENT)).isEqualTo(3);
        assertThat(d.lastWasAutovacuum()).as("not read as autovacuum's: %s", row.get(DATA_MOVES.LAST_TRANSIENT)).isFalse();
        assertThat(d.needsOperator()).as("the third strike pages").isTrue();
    }

    private void behindAutovacuumAlone(Drop d, String relation) throws Exception {
        AutovacuumTestSupport.crawlingAutovacuum(d.su(), relation);
        attempts(d, 5);

        var row = d.row();
        assertThat(AutovacuumTestSupport.autovacuumPidsOn(d.su(), relation)).as("non-vacuity: an autovacuum worker still holds %s", relation).isNotEmpty();
        assertThat(row.get(DATA_MOVES.COMPLETED_AT)).as("the drop has not completed behind it").isNull();
        assertThat(row.get(DATA_MOVES.FAILED_AT)).isNull();
        assertThat(row.get(DATA_MOVES.TRANSIENT_RETRIES)).as("non-vacuity: five attempts each failed (%s)", row.get(DATA_MOVES.LAST_TRANSIENT)).isEqualTo(5);
        assertThat(d.needsOperator()).as("behind autovacuum alone: no page").isFalse();
        assertThat(d.lastWasAutovacuum()).as("the row says the last failure was autovacuum's").isTrue();

        AutovacuumTestSupport.cancelCrawl(d.su(), relation);
        assertThat(AutovacuumTestSupport.autovacuumPidsOn(d.su(), relation)).isEmpty();
        cycle(d);

        var done = d.row();
        assertThat(done.get(DATA_MOVES.COMPLETED_AT)).as("completes on the next attempt (%s)", done.get(DATA_MOVES.LAST_TRANSIENT)).isNotNull();
        assertThat(PgCatalogProbes.columnExists(d.ctx(), "nexus", "chunks", "collection")).as("the real on_complete dropped the name column").isFalse();
    }

    @Test
    void theReadCoversEveryRelationTheDropLocksExclusively() throws Exception {
        try (StoreClones stores = StoreClones.boot(Rdr229PostDropSchemaFixture::bootPreDropStore)) {
            Connection su = stores.copy();
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            try {
                assertThat(P41DropMove.registerIfAbsent(ctx, "9.9.9-p41-av")).isTrue();
                var move = DataMoveRegistry.reload(ctx, P41DropMove.LABEL).orElseThrow();
                MoveSql.runOnComplete(su, NameKeyDropMove.onComplete());   // the name keys go before P4.1's drop, here as on a real store
                su.setAutoCommit(false);
                ctx.select(DSL.function("set_config", String.class, DSL.val(P41DropBuilds.SETTING), P41DropBuilds.value(), DSL.inline(true))).fetch();

                MoveSql.runOnComplete(su, P41DropMove.onComplete());

                var locked = AutovacuumTestSupport.lockedExclusively(su);
                assertThat(locked).as("non-vacuity: the drop holds its locks").contains("chunks", "topic_assignments");
                assertThat(locked.stream().filter(r -> !r.equals("chunks") && !r.startsWith("chunks_")))
                    .containsExactlyInAnyOrderElementsOf(AutovacuumBlockers.exclusiveRelations(move));
                su.rollback();
                su.setAutoCommit(true);
            } finally {
                stores.dropCopies();
            }
        }
    }

    @Test
    void anAutovacuumOnALeaf_isNeverAStrike_andTheDropCompletesOnceItIsGone() throws Exception {
        onAPreDropStore(su -> AutovacuumTestSupport.deadTuplesInOneLeaf(su, "p41-av-bulk", "p41"), this::behindAutovacuumAlone);
    }

    @Test
    void anAutovacuumOnAChildTable_isNoStrike_andTheDropCompletesOnceItIsGone() throws Exception {
        onAPreDropStore(su -> AutovacuumTestSupport.deadTuplesInAssignments(su, "p41-av-assign", "p41-assign"), this::behindAutovacuumAlone);
    }

    @Test
    void aReaderAlone_isAStrike() throws Exception {
        onAPreDropStore(su -> "chunks", (d, chunks) -> {
            try (Connection reader = d.stores().sessionOf(d.su())) {
                reader.setAutoCommit(false);
                AutovacuumTestSupport.read(reader, chunks);
                attempts(d, 3);
                assertThreeStrikes(d);
                reader.rollback();
            }
        });
    }

    @Test
    void aWriterOnAChildTable_besideTheAutovacuum_keepsTheFailureAStrike() throws Exception {
        onAPreDropStore(su -> AutovacuumTestSupport.deadTuplesInOneLeaf(su, "p41-av-writer", "p41-writer"), (d, leaf) -> {
            AutovacuumTestSupport.crawlingAutovacuum(d.su(), leaf);
            try (Connection writer = d.stores().sessionOf(d.su())) {
                writer.setAutoCommit(false);
                AutovacuumTestSupport.write(writer, "catalog_document_chunks");
                attempts(d, 3);
                assertThat(AutovacuumTestSupport.autovacuumPidsOn(d.su(), leaf)).as("non-vacuity: the autovacuum held the leaf beside the writer").isNotEmpty();
                assertThreeStrikes(d);
                writer.rollback();
            }
        });
    }
}
