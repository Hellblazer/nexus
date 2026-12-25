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
        return worker(resetInstaller(), 0, new DataMoveFailureHandler(adminConnection, WORKER_NAME, clock, Duration.ofMillis(50)),
            new VerifyingFinisher(), true, clock);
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
    void anAutovacuumOnALeaf_isNotAStrike_theEventNamesItsPid_andTheSwapCompletesOnceItIsGone() throws Exception {
        seed("av");
        registerSwaps();
        Crawl crawl = crawlingAutovacuumOnADeadLeaf("av");
        var w = productionWorkerOnClock();

        var held = new java.util.TreeSet<Integer>(autovacuumPidsOn(crawl.relation()));
        List<String> events = events(() -> {
            w.runCycle();
            held.addAll(autovacuumPidsOn(crawl.relation()));
            for (int i = 0; i < 4; i++) {
                cycle(w, CHUNKS_SWAP);   // five attempts, 60 s apart: two more than the three that used to page
                held.addAll(autovacuumPidsOn(crawl.relation()));
            }
        });

        assertThat(completedAt(CHUNKS_SWAP)).as("the autovacuum still holds the leaf: the swap has not completed").isNull();
        assertThat(retries(CHUNKS_SWAP)).as("each attempt is a transient: the row's count goes up").isEqualTo(5);
        assertThat(count(events, "data_move_needs_operator")).as("five lock timeouts behind autovacuum alone: no page").isZero();
        assertThat(w.states().state(CHUNKS_SWAP).orElseThrow().needsOperator()).isFalse();
        assertThat(count(events, "data_move_blocked_by_autovacuum")).as("every attempt says who held the leaf").isEqualTo(5);
        var named = events.stream().filter(e -> e.contains("event=data_move_blocked_by_autovacuum label=\"" + CHUNKS_SWAP + "\" step=on_complete")).toList();
        assertThat(named).as("the event names the swap and the step, once an attempt").hasSize(5);
        assertThat(held).as("non-vacuity: workers were seen holding the leaf (the first was %s)", crawl.pid()).isNotEmpty();
        for (String e : named) {
            var pids = java.util.Arrays.stream(e.replaceAll(".* pids=\"([0-9,]*)\".*", "$1").split(",")).map(Integer::valueOf).toList();
            assertThat(held).as("the pids the event names are workers that held the leaf: " + pids).containsAll(pids);
            assertThat(e).as("and it names the leaf").contains(crawl.relation());
        }

        // lift the crawl: the superuser's request for a conflicting lock waits deadlock_timeout, and PostgreSQL cancels the autovacuum that blocks it
        AutovacuumTestSupport.cancelCrawl(su, crawl.relation());
        assertThat(autovacuumPidsOn(crawl.relation())).as("no autovacuum worker holds the leaf any more").isEmpty();
        cycle(w, CHUNKS_SWAP);

        assertThat(completedAt(CHUNKS_SWAP)).as("the swap completes on the next attempt").isNotNull();
        assertThat(w.states().state(CHUNKS_SWAP).map(MoveStates.State::needsOperator).orElse(false)).isFalse();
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
