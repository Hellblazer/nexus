// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import dev.nexus.service.PgContainerHelper;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.slf4j.LoggerFactory;

import java.sql.Connection;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;

/**
 * swap-autovacuum (Sam's ruling 2026-12-14), the 6e failure on a real server: the chunks swap's {@code on_complete} times out on its 700 ms lock bound behind
 * an AUTOVACUUM of a {@code nexus.chunks} leaf, which holds SHARE UPDATE EXCLUSIVE for as long as the leaf takes. PostgreSQL never cancels the autovacuum for
 * it (the bound is below {@code deadlock_timeout}), so before this change three attempts sent the move to needs-an-operator.
 *
 * <p>The autovacuum is a real worker, held on the leaf by {@link AutovacuumTestSupport} (which says how). It runs as the engine's NON-superuser role (the
 * swap's own session); the test's superuser sets up and lifts.
 *
 * <p>The retry cadence of an autovacuum-only failure is 60 s ({@link MoveRetryPolicy#AUTOVACUUM_RETRY}), read from the row; the test's clock steps it.
 *
 * <p>nexus-qouqu.1.30 (engine-service-v1.0.6 leg B): the attempt after an autovacuum-only failure, with no index build in flight, waits past
 * {@code deadlock_timeout} (the server's setting plus 150 ms, {@link AutovacuumBlockers#pastDeadlockLockTimeoutMs}) under its own 1400 ms statement bound, so PostgreSQL cancels the ordinary autovacuum that blocks it and the
 * swap completes. Before, the swap waited out the whole vacuum (31.5 min of one leaf on the leg B fixture), gate 2 stayed shut, and the reconciler rebuilt
 * a name index a completion had ended. With a build in flight the attempt defers for it and asks for no lock (nexus-hnpy4).
 */
class Rdr229SwapMovesAutovacuumIntegrationTest extends Rdr229SwapMovesFixtures {

    private final DataMoveFailureIntegrationTest.MutableClock clock = new DataMoveFailureIntegrationTest.MutableClock();
    private Connection holder;

    @AfterEach
    void liftEverything() throws Exception {
        if (holder != null) {
            holder.rollback();
            holder.close();
            holder = null;
        }
        AutovacuumTestSupport.restore(su);
    }

    // ── the scenario's fixtures ──────────────────────────────────────────────────────────────────────────────

    private record Crawl(int pid, String relation) { }

    private Crawl crawlingAutovacuumOnADeadLeaf(String tag) throws Exception {
        String tenant = "p33c-" + tag + "-bulk";
        tenantsUsed.add(tenant);
        String leaf = AutovacuumTestSupport.deadTuplesInOneLeaf(su, tenant, tag);
        return new Crawl(AutovacuumTestSupport.crawlingAutovacuum(su, leaf), leaf);
    }

    private java.util.Set<Integer> autovacuumPidsOn(String leaf) {
        return AutovacuumTestSupport.autovacuumPidsOn(su, leaf);
    }

    private DataMoveWorker productionWorkerOnClock() throws Exception {
        return productionWorkerOnClock(new VerifyingFinisher());
    }

    private DataMoveWorker productionWorkerOnClock(VerifyingFinisher finisher) throws Exception {
        return worker(resetInstaller(), 0, new DataMoveFailureHandler(adminConnection, WORKER_NAME, clock, Duration.ofMillis(50)),
            finisher, true, clock);
    }

    private int retries(String label) {
        return ctx().select(DSL.field(DSL.name("transient_retries"), Integer.class)).from(table("nexus", "data_moves"))
            .where(LABEL.eq(label)).fetchOne(0, Integer.class);
    }

    private void cycle(DataMoveWorker w, String label) {
        clock.advance(MoveRetryPolicy.backoff(DataMoveRegistry.reload(ctx(), label).orElseThrow()).plusSeconds(1));
        w.runCycle();
    }

    private static List<String> events(Runnable body) {
        Logger root = (Logger) LoggerFactory.getLogger(org.slf4j.Logger.ROOT_LOGGER_NAME);
        ListAppender<ILoggingEvent> logs = new ListAppender<>();
        logs.start();
        root.addAppender(logs);
        try {
            body.run();
            return new ArrayList<>(logs.list.stream().map(ILoggingEvent::getFormattedMessage).filter(m -> m.contains("event=data_move_")).toList());
        } finally {
            root.detachAppender(logs);
            logs.stop();
        }
    }

    private static long count(List<String> events, String name) {
        return events.stream().filter(e -> e.contains("event=" + name + " ")).count();
    }

    // ── scenarios ──────────────────────────────────────────────────────────────────────────────────────────

    @Test
    void anAutovacuumOnALeaf_isNotAStrike_andTheNextAttemptWaitsPastDeadlockTimeout_soPostgresCancelsItAndTheSwapCompletes() throws Exception {
        seed("av");
        registerSwaps();
        Crawl crawl = crawlingAutovacuumOnADeadLeaf("av");
        var w = productionWorkerOnClock();

        var held = new java.util.TreeSet<Integer>(autovacuumPidsOn(crawl.relation()));
        List<String> first = events(w::runCycle);
        held.addAll(autovacuumPidsOn(crawl.relation()));

        assertThat(completedAt(CHUNKS_SWAP)).as("the first attempt keeps the 700 ms bound and times out behind the autovacuum").isNull();
        assertThat(retries(CHUNKS_SWAP)).as("a transient: the row's count goes up").isEqualTo(1);
        assertThat(count(first, "data_move_needs_operator")).isZero();
        var named = first.stream().filter(e -> e.contains("event=data_move_blocked_by_autovacuum label=\"" + CHUNKS_SWAP + "\" step=on_complete")).toList();
        assertThat(named).as("the event names the swap and the step").hasSize(1);
        assertThat(held).as("non-vacuity: workers were seen holding the leaf (the first was %s)", crawl.pid()).isNotEmpty();
        var pids = java.util.Arrays.stream(named.get(0).replaceAll(".* pids=\"([0-9,]*)\".*", "$1").split(",")).map(Integer::valueOf).toList();
        assertThat(held).as("the pids the event names are workers that held the leaf: " + pids).containsAll(pids);
        assertThat(named.get(0)).as("and it names the leaf").contains(crawl.relation());
        assertThat(autovacuumPidsOn(crawl.relation())).as("premise of the retry: an autovacuum worker still holds the leaf").isNotEmpty();

        // the crawl is NOT lifted: the retry itself must get past it
        List<String> second = events(() -> cycle(w, CHUNKS_SWAP));

        assertThat(count(second, "data_move_lock_wait_past_deadlock_timeout")).as("the retry says it waits past deadlock_timeout").isEqualTo(1);
        assertThat(count(second, "data_move_blocked_by_autovacuum")).as("and is not blocked again").isZero();
        assertThat(completedAt(CHUNKS_SWAP)).as("PostgreSQL cancelled the autovacuum for the retry, which completed").isNotNull();
        assertThat(w.states().state(CHUNKS_SWAP).map(MoveStates.State::needsOperator).orElse(false)).isFalse();
    }

    @Test
    void withABuildInFlight_theRetryDefersForTheBuild_asksForNoLock_andEndsNothing() throws Exception {
        seed("avb");
        registerSwaps();
        Crawl crawl = crawlingAutovacuumOnADeadLeaf("avb");
        VerifyingFinisher finisher = new VerifyingFinisher();
        var w = productionWorkerOnClock(finisher);

        List<String> first = events(w::runCycle);
        assertThat(count(first, "data_move_blocked_by_autovacuum")).as("premise: the first attempt timed out behind the autovacuum").isEqualTo(1);

        // a build in flight, as the detector reads it (nexus-hnpy4): the swap is a move gate 2 stands on, so it waits for the build instead of ending it
        java.util.concurrent.atomic.AtomicInteger reads = new java.util.concurrent.atomic.AtomicInteger();
        finisher.buildWait.detector = ctx -> {
            reads.incrementAndGet();
            return new dev.nexus.service.db.PciBuilders.Building(1, List.of(0));
        };
        int retriesBefore = retries(CHUNKS_SWAP);
        List<String> second = events(() -> cycle(w, CHUNKS_SWAP));

        assertThat(reads.get()).as("non-vacuity: the retry read the builds").isPositive();
        assertThat(w.states().state(CHUNKS_SWAP).map(MoveStates.State::reason).orElse("")).as("the retry defers for the build")
            .startsWith(BuildWait.REASON_PREFIX);
        assertThat(count(second, "data_move_lock_wait_past_deadlock_timeout")).as("no wait past deadlock_timeout").isZero();
        assertThat(count(second, "data_move_blocked_by_autovacuum")).as("no lock was asked for, so nothing timed out").isZero();
        assertThat(retries(CHUNKS_SWAP)).as("a deferral is not a strike").isEqualTo(retriesBefore);
        assertThat(completedAt(CHUNKS_SWAP)).isNull();
        assertThat(autovacuumPidsOn(crawl.relation())).as("nothing cancelled the autovacuum").isNotEmpty();
    }

    @Test
    void aClientTransactionHoldingTheLeaf_stillCountsAndLatchesAtThree() throws Exception {
        seed("avc");
        registerSwaps();
        String leaf = chunkLeaves().get(0);
        holder = pg.createConnection("");
        holder.setAutoCommit(false);
        lock(holder, leaf, PgContainerHelper.LockMode.SHARE_UPDATE_EXCLUSIVE);
        var w = productionWorkerOnClock();

        List<String> events = events(() -> {
            w.runCycle();
            cycle(w, CHUNKS_SWAP);
            cycle(w, CHUNKS_SWAP);
        });

        assertThat(count(events, "data_move_blocked_by_autovacuum")).as("a client session is not autovacuum").isZero();
        assertThat(count(events, "data_move_needs_operator")).as("the third lock timeout pages, as it always did").isEqualTo(1);
        assertThat(w.states().state(CHUNKS_SWAP).orElseThrow().needsOperator()).isTrue();
        assertThat(completedAt(CHUNKS_SWAP)).isNull();
    }
}
