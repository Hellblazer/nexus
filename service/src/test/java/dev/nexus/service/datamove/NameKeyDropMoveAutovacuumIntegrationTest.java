// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.db.PciBuilders;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestMethodOrder;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import java.sql.Connection;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.TimeUnit;

/**
 * nexus-e2mid, the 8.2.0 upgrade's failure in the release rehearsal: the name-key drop move's {@code on_complete} takes ACCESS EXCLUSIVE on the chunks tree
 * under a 700 ms lock bound, and an AUTOVACUUM of a leaf the stamp move had just rewritten held it. The bound is below {@code deadlock_timeout}, so
 * PostgreSQL never cancels the autovacuum, and each 55P03 counted as a strike: needs-an-operator at the third, and the 30, 60, 120 ... s ladder after it,
 * which outlasted the vacuum. The REAL move ({@link NameKeyDropMove#registerIfAbsent}) is run by the production worker behind a real autovacuum worker
 * ({@link AutovacuumTestSupport}); the test's clock steps the move's own backoff.
 *
 * <p>The drop asks ACCESS EXCLUSIVE, so anything holding any lock on a relation it alters stops it: a reader or a writer, beside the autovacuum or
 * alone, keeps the failure a strike, and an autovacuum of another of those relations is no strike. A reader or writer that began after the drop asked
 * for its locks only queued behind it and is not counted. The one test that completes the drop runs last, as the keys it drops are gone from the class's
 * container afterwards.
 */
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class NameKeyDropMoveAutovacuumIntegrationTest extends DataMoveIntegrationBase {

    private static final String LABEL_UNDER_TEST = NameKeyDropMove.LABEL;

    private final DataMoveFailureIntegrationTest.MutableClock clock = new DataMoveFailureIntegrationTest.MutableClock();
    private final List<Connection> clients = new ArrayList<>();

    @AfterEach
    void liftEverything() throws Exception {
        for (Connection c : clients) {
            c.rollback();
            c.close();
        }
        clients.clear();
        AutovacuumTestSupport.restore(su);
    }

    private static CompletionCheck.Result latched() {
        return new CompletionCheck.Result(true, true, true, List.of(), List.of(), true, 0L, List.of(), List.of(), "",
            CompletionCheck.Dangling.UNREAD, false, true, false, false, CompletionCheck.RenameState.NOT_READ);
    }

    private long keysPresent() {
        List<NameKeyDropMove.NameKey> all = new ArrayList<>(NameKeyDropMove.NAME_KEYS);
        all.add(NameKeyDropMove.QUEUE_KEY);
        return all.stream().filter(k -> PgCatalogProbes.constraintExists(ctx(), k.constraint())).count();
    }

    /** A client session of its own, not in autocommit: what it locks it holds until the test ends. */
    private Connection client() throws Exception {
        Connection c = pg.createConnection("");
        clients.add(c);
        c.setAutoCommit(false);
        return c;
    }

    private DataMoveWorker registeredDropWorker(VerifyingFinisher finisher) throws Exception {
        assertThat(NameKeyDropMove.registerIfAbsent(latched(), ctx(), "9.9.9-namekey-av")).isTrue();
        assertThat(keysPresent()).as("non-vacuity: the keys the move drops are there").isPositive();
        return worker(resetInstaller(), 0, new DataMoveFailureHandler(adminConnection, WORKER_NAME, clock, Duration.ofMillis(50)),
            finisher, true, clock);
    }

    private int retries() {
        return ctx().select(DSL.field(DSL.name("transient_retries"), Integer.class)).from(table("nexus", "data_moves"))
            .where(LABEL.eq(LABEL_UNDER_TEST)).fetchOne(0, Integer.class);
    }

    private String lastTransient() {
        return ctx().select(DSL.field(DSL.name("last_transient"), String.class)).from(table("nexus", "data_moves"))
            .where(LABEL.eq(LABEL_UNDER_TEST)).fetchOne(0, String.class);
    }

    private boolean lastWasAutovacuum() {
        return MoveRetryPolicy.lastWasAutovacuum(DataMoveRegistry.reload(ctx(), LABEL_UNDER_TEST).orElseThrow());
    }

    private boolean needsOperator(DataMoveWorker w) {
        return w.states().state(LABEL_UNDER_TEST).orElseThrow().needsOperator();
    }

    private void cycle(DataMoveWorker w) {
        clock.advance(MoveRetryPolicy.backoff(DataMoveRegistry.reload(ctx(), LABEL_UNDER_TEST).orElseThrow()).plusSeconds(1));
        w.runCycle();
    }

    private void attempts(DataMoveWorker w, int count) {
        w.runCycle();
        for (int i = 1; i < count; i++) {
            cycle(w);
        }
    }

    private void assertThreeStrikes(DataMoveWorker w) {
        assertThat(retries()).as("non-vacuity: three attempts each failed").isEqualTo(3);
        assertThat(lastWasAutovacuum()).as("not read as autovacuum's: %s", lastTransient()).isFalse();
        assertThat(needsOperator(w)).as("the third strike pages").isTrue();
        assertThat(completedAt(LABEL_UNDER_TEST)).isNull();
    }

    private static void hold(Connection c, String how, String relation) {
        switch (how) {
            case "read" -> AutovacuumTestSupport.read(c, relation);
            case "read-for-share" -> AutovacuumTestSupport.readForShare(c, relation);
            case "write" -> AutovacuumTestSupport.write(c, relation);
            default -> throw new IllegalArgumentException(how);
        }
    }

    @ParameterizedTest
    @ValueSource(strings = {"read", "read-for-share"})
    @Order(1)
    void aReaderAlone_isAStrike(String how) throws Exception {
        var w = registeredDropWorker(new VerifyingFinisher());
        hold(client(), how, "chunks");

        attempts(w, 3);

        assertThreeStrikes(w);
    }

    @ParameterizedTest
    @ValueSource(strings = {"read", "read-for-share"})
    @Order(2)
    void aReaderBesideTheAutovacuum_keepsTheFailureAStrike(String how) throws Exception {
        String leaf = AutovacuumTestSupport.deadTuplesInOneLeaf(su, "namekey-av-" + how, "namekey-" + how);
        var w = registeredDropWorker(new VerifyingFinisher());
        AutovacuumTestSupport.crawlingAutovacuum(su, leaf);
        hold(client(), how, "chunks");

        attempts(w, 3);

        assertThat(AutovacuumTestSupport.autovacuumPidsOn(su, leaf)).as("non-vacuity: the autovacuum held the leaf beside the reader").isNotEmpty();
        assertThreeStrikes(w);
    }

    @ParameterizedTest
    @ValueSource(strings = {"read", "write"})
    @Order(3)
    void aTransactionThatBeganAfterTheDropAskedForItsLocks_isNotCounted(String how) throws Exception {
        String leaf = AutovacuumTestSupport.deadTuplesInOneLeaf(su, "namekey-av-late-" + how, "namekey-late-" + how);
        var finisher = new VerifyingFinisher();
        var detector = finisher.buildWait.detector;
        // the reads between the failure and the holders' read take a while: a holder's age is taken as of the failure, not as of the read
        finisher.buildWait.detector = ctx -> {
            sleep(Duration.ofMillis(1_500));
            return detector.apply(ctx);
        };
        var w = registeredDropWorker(finisher);
        AutovacuumTestSupport.crawlingAutovacuum(su, leaf);
        Connection late = client();
        try (Connection poll = pg.createConnection("")) {
            var queued = AutovacuumTestSupport.onceADropWaits(poll, Duration.ofMillis(200), () -> hold(late, how, leaf));
            w.runCycle();
            queued.get(30, TimeUnit.SECONDS);
        }

        assertThat(clientHolds(leaf, how.equals("write") ? "RowExclusiveLock" : "AccessShareLock"))
            .as("non-vacuity: the queued client was granted the leaf and still holds it").isTrue();
        assertThat(retries()).isEqualTo(1);
        assertThat(lastWasAutovacuum()).as("a %s queued behind the drop did not block it: %s", how, lastTransient()).isTrue();
    }

    /**
     * The exception to the age filter: a manual VACUUM or a CONCURRENTLY command holds SHARE UPDATE EXCLUSIVE at session level, so a young
     * transaction says nothing about how long the lock has been held.
     */
    @Test
    @Order(3)
    void aShareUpdateExclusiveHolder_countsWhateverItsTransactionsAge() throws Exception {
        PgContainerHelper.runSuperuserTestChangelog(su, "db/changelog-test/db.changelog-test-objects.xml", "databasechangelog_test_objects_e2mid", Map.of());
        String leaf = AutovacuumTestSupport.deadTuplesInOneLeaf(su, "namekey-av-sue", "namekey-sue");
        var w = registeredDropWorker(new VerifyingFinisher());
        AutovacuumTestSupport.crawlingAutovacuum(su, leaf);
        Connection late = client();
        try (Connection poll = pg.createConnection("")) {
            // the mode a manual VACUUM and the CONCURRENTLY commands hold, taken by a transaction that began during the drop's wait
            var queued = AutovacuumTestSupport.onceADropWaits(poll, Duration.ofMillis(200), () -> PgContainerHelper.lockTable(late,
                table("nexus", "topic_assignments"), PgContainerHelper.LockMode.SHARE_UPDATE_EXCLUSIVE));
            w.runCycle();
            queued.get(30, TimeUnit.SECONDS);
        }

        assertThat(clientHolds("topic_assignments", "ShareUpdateExclusiveLock")).as("non-vacuity: the client holds the lock").isTrue();
        assertThat(retries()).isEqualTo(1);
        assertThat(lastWasAutovacuum()).as("not read as autovacuum's: %s", lastTransient()).isFalse();
    }

    /**
     * An autovacuum worker is read whatever its age. Its SHARE UPDATE EXCLUSIVE on the table passes the filter by its mode as well, so the
     * exemption shows on the locks it takes in another mode: ROW EXCLUSIVE on the leaf's indexes.
     */
    @Test
    @Order(3)
    void anAutovacuumWorker_isReadWhateverItsTransactionsAge() throws Exception {
        String leaf = AutovacuumTestSupport.deadTuplesInOneLeaf(su, "namekey-av-young", "namekey-young");
        assertThat(NameKeyDropMove.registerIfAbsent(latched(), ctx(), "9.9.9-namekey-av")).isTrue();
        var move = DataMoveRegistry.reload(ctx(), LABEL_UNDER_TEST).orElseThrow();
        List<String> indexes = ctx().select(DSL.field(DSL.name("indexname"), String.class))
            .from(DSL.table(DSL.name("pg_catalog", "pg_indexes")))
            .where(DSL.field(DSL.name("schemaname"), String.class).eq("nexus")).and(DSL.field(DSL.name("tablename"), String.class).eq(leaf))
            .fetch(0, String.class);
        assertThat(indexes).as("non-vacuity: the leaf is indexed").isNotEmpty();
        AutovacuumTestSupport.crawlingAutovacuum(su, leaf);

        // a failure raised an hour ago: every transaction on the server, the worker's among them, is younger than the cutoff
        var hold = AutovacuumBlockers.read(ctx(), move, System.nanoTime() - Duration.ofHours(1).toNanos());

        assertThat(hold).isNotNull();
        assertThat(hold.relations().split(",")).contains(leaf).containsAnyElementsOf(indexes);
    }

    private static void sleep(Duration d) {
        try {
            Thread.sleep(d);
        } catch (InterruptedException e) {
            throw new IllegalStateException(e);
        }
    }

    private boolean clientHolds(String relation, String mode) {
        var l = DSL.table(DSL.name("pg_catalog", "pg_locks")).as("l");
        var c = DSL.table(DSL.name("pg_catalog", "pg_class")).as("c");
        var a = DSL.table(DSL.name("pg_catalog", "pg_stat_activity")).as("a");
        return ctx().fetchExists(ctx().selectOne().from(l)
            .join(c).on(DSL.field(DSL.name("c", "oid")).eq(DSL.field(DSL.name("l", "relation"))))
            .join(a).on(DSL.field(DSL.name("a", "pid")).eq(DSL.field(DSL.name("l", "pid"))))
            .where(DSL.field(DSL.name("c", "relname"), String.class).eq(relation))
            .and(DSL.field(DSL.name("l", "mode"), String.class).eq(mode))
            .and(DSL.field(DSL.name("l", "granted"), Boolean.class).isTrue())
            .and(DSL.field(DSL.name("a", "backend_type"), String.class).eq("client backend")));
    }

    @ParameterizedTest
    @ValueSource(strings = {"catalog_collections", "topic_assignments"})
    @Order(4)
    void aWriterOnAnotherTableTheDropLocks_besideTheAutovacuum_keepsTheFailureAStrike(String written) throws Exception {
        String leaf = AutovacuumTestSupport.deadTuplesInOneLeaf(su, "namekey-av-w-" + written, "namekey-w-" + written);
        var w = registeredDropWorker(new VerifyingFinisher());
        AutovacuumTestSupport.crawlingAutovacuum(su, leaf);
        hold(client(), "write", written);

        attempts(w, 3);

        assertThat(AutovacuumTestSupport.autovacuumPidsOn(su, leaf)).as("non-vacuity: the autovacuum held the leaf beside the writer").isNotEmpty();
        assertThreeStrikes(w);
    }

    @Test
    @Order(5)
    void anAutovacuumOnAnotherTableTheDropLocks_isNoStrike() throws Exception {
        String relation = AutovacuumTestSupport.deadTuplesInAssignments(su, "namekey-av-assign", "namekey-assign");
        var w = registeredDropWorker(new VerifyingFinisher());
        AutovacuumTestSupport.crawlingAutovacuum(su, relation);

        attempts(w, 4);

        assertThat(AutovacuumTestSupport.autovacuumPidsOn(su, relation)).as("non-vacuity: the autovacuum still holds the table").isNotEmpty();
        assertThat(retries()).isEqualTo(4);
        assertThat(needsOperator(w)).isFalse();
        assertThat(lastWasAutovacuum()).as("read as autovacuum's: %s", lastTransient()).isTrue();
    }

    /**
     * A deferral behind an index build records no failure, so it must not leave the autovacuum ceiling's clock running: without that, one
     * autovacuum-only failure, then more than the ceiling of deferrals, then one more such failure paged at once, saying autovacuum had blocked
     * the move all along.
     */
    @Test
    @Order(6)
    void aDeferralBehindAnIndexBuild_endsTheAutovacuumCeilingsClock() throws Exception {
        String leaf = AutovacuumTestSupport.deadTuplesInOneLeaf(su, "namekey-av-defer", "namekey-defer");
        var finisher = new VerifyingFinisher();
        var detector = finisher.buildWait.detector;
        var w = registeredDropWorker(finisher);
        AutovacuumTestSupport.crawlingAutovacuum(su, leaf);
        w.runCycle();
        assertThat(lastWasAutovacuum()).as("non-vacuity: the first failure was autovacuum's: %s", lastTransient()).isTrue();

        finisher.buildWait.detector = ctx -> new PciBuilders.Building(1, List.of());
        for (int i = 0; i < 2; i++) {
            clock.advance(MoveRetryPolicy.AUTOVACUUM_CEILING);
            w.runCycle();
        }
        assertThat(w.states().state(LABEL_UNDER_TEST).orElseThrow().reason()).as("non-vacuity: the move deferred").startsWith("waiting for in-flight index builds");
        assertThat(retries()).as("a deferral counts nothing").isEqualTo(1);

        finisher.buildWait.detector = detector;
        cycle(w);

        assertThat(AutovacuumTestSupport.autovacuumPidsOn(su, leaf)).isNotEmpty();
        assertThat(retries()).isEqualTo(2);
        assertThat(lastWasAutovacuum()).isTrue();
        assertThat(needsOperator(w)).as("autovacuum blocked two attempts, not the whole hour between them").isFalse();
    }

    /** A paused move records no failure either, and resume keeps the retry count: the pause must not count towards the ceiling. */
    @Test
    @Order(7)
    void aPause_endsTheAutovacuumCeilingsClock() throws Exception {
        String leaf = AutovacuumTestSupport.deadTuplesInOneLeaf(su, "namekey-av-pause", "namekey-pause");
        var w = registeredDropWorker(new VerifyingFinisher());
        AutovacuumTestSupport.crawlingAutovacuum(su, leaf);
        w.runCycle();
        assertThat(lastWasAutovacuum()).as("non-vacuity: the first failure was autovacuum's: %s", lastTransient()).isTrue();

        DataMoveTestFixtures.pause(ctx(), LABEL_UNDER_TEST, true);
        clock.advance(MoveRetryPolicy.AUTOVACUUM_CEILING.multipliedBy(2));
        w.runCycle();
        assertThat(retries()).as("non-vacuity: the paused move was not run").isEqualTo(1);
        DataMoveTestFixtures.pause(ctx(), LABEL_UNDER_TEST, false);
        cycle(w);

        assertThat(AutovacuumTestSupport.autovacuumPidsOn(su, leaf)).isNotEmpty();
        assertThat(retries()).isEqualTo(2);
        assertThat(lastWasAutovacuum()).isTrue();
        assertThat(needsOperator(w)).as("autovacuum blocked two attempts, not the hour the move was paused").isFalse();
    }

    @Test
    @Order(8)
    void theReadCoversEveryRelationTheDropLocksExclusively() throws Exception {
        assertThat(NameKeyDropMove.registerIfAbsent(latched(), ctx(), "9.9.9-namekey-av")).isTrue();
        var move = DataMoveRegistry.reload(ctx(), LABEL_UNDER_TEST).orElseThrow();
        // the queue's table is gone from this schema and the drop's text skips it then: a stand-in, so the list's entry for it is checked too
        var queue = DSL.name("nexus", NameKeyDropMove.QUEUE_KEY.table());
        DSL.using(su, SQLDialect.POSTGRES).createTable(queue).column("id", SQLDataType.INTEGER).execute();
        Connection c = client();
        try {
            MoveSql.runOnComplete(c, NameKeyDropMove.onComplete());

            var locked = AutovacuumTestSupport.lockedExclusively(c);
            assertThat(locked).as("non-vacuity: the drop holds its locks").contains("chunks", "catalog_collections");
            assertThat(locked.stream().filter(r -> !r.equals("chunks") && !r.startsWith("chunks_")))
                .containsExactlyInAnyOrderElementsOf(AutovacuumBlockers.exclusiveRelations(move));
        } finally {
            c.rollback();   // first: the client's own lock on the stand-in would hold the drop of it forever
            DSL.using(su, SQLDialect.POSTGRES).dropTable(queue).execute();
        }
    }

    @Test
    @Order(9)
    void anAutovacuumOnALeaf_isNeverAStrike_andTheDropCompletesOnceItIsGone() throws Exception {
        String leaf = AutovacuumTestSupport.deadTuplesInOneLeaf(su, "namekey-av-bulk", "namekey");
        var w = registeredDropWorker(new VerifyingFinisher());
        long keysBefore = keysPresent();
        AutovacuumTestSupport.crawlingAutovacuum(su, leaf);

        attempts(w, 5);   // two more than the three that used to page

        assertThat(AutovacuumTestSupport.autovacuumPidsOn(su, leaf)).as("non-vacuity: an autovacuum worker still holds the leaf").isNotEmpty();
        assertThat(completedAt(LABEL_UNDER_TEST)).as("the drop has not completed behind it").isNull();
        assertThat(keysPresent()).isEqualTo(keysBefore);
        assertThat(retries()).as("non-vacuity: five attempts each failed and were recorded").isEqualTo(5);
        assertThat(needsOperator(w)).as("five lock timeouts behind autovacuum alone: no page").isFalse();
        var move = DataMoveRegistry.reload(ctx(), LABEL_UNDER_TEST).orElseThrow();
        assertThat(MoveRetryPolicy.lastWasAutovacuum(move)).as("the row says the last failure was autovacuum's").isTrue();
        assertThat(MoveRetryPolicy.backoff(move)).as("the 60 s cadence, not the ladder").isEqualTo(MoveRetryPolicy.AUTOVACUUM_RETRY);

        AutovacuumTestSupport.cancelCrawl(su, leaf);
        assertThat(AutovacuumTestSupport.autovacuumPidsOn(su, leaf)).as("no autovacuum worker holds the leaf any more").isEmpty();
        cycle(w);

        assertThat(completedAt(LABEL_UNDER_TEST)).as("the drop completes on the next attempt").isNotNull();
        assertThat(keysPresent()).as("every name key is gone").isZero();
        assertThat(w.states().state(LABEL_UNDER_TEST).map(MoveStates.State::needsOperator).orElse(false)).isFalse();
    }
}
