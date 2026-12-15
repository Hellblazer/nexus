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
import java.util.HexFormat;
import java.util.List;
import java.util.Map;

/**
 * swap-autovacuum (Sam's ruling 2026-12-14), the 6e failure on a real server: the chunks swap's {@code on_complete} times out on its 700 ms lock bound behind
 * an AUTOVACUUM of a {@code nexus.chunks} leaf, which holds SHARE UPDATE EXCLUSIVE for as long as the leaf takes. PostgreSQL never cancels the autovacuum for
 * it (the bound is below {@code deadlock_timeout}), so before this change three attempts sent the move to needs-an-operator.
 *
 * <p><b>How the autovacuum is made to hold the leaf.</b> The server runs {@code autovacuum_naptime=1}. A tenant's 1500 chunks are written into a leaf and deleted
 * (dead tuples), the leaf's autovacuum is off while that happens, and then switched on with {@code autovacuum_vacuum_threshold=0},
 * {@code autovacuum_vacuum_scale_factor=0}, {@code autovacuum_vacuum_cost_delay=100} and {@code autovacuum_vacuum_cost_limit=1}: the worker is launched on the
 * next nap and sleeps after nearly every page, so it keeps the leaf for minutes. The test waits until {@code pg_locks} shows that worker holding the leaf.
 * It runs as the engine's NON-superuser role (the swap's own session); the test's superuser sets up and lifts. A SHARE UPDATE EXCLUSIVE request from the
 * superuser is how the crawl is lifted: it waits {@code deadlock_timeout} and PostgreSQL cancels the autovacuum that blocks it.
 */
class Rdr229SwapMovesAutovacuumIntegrationTest extends Rdr229SwapMovesFixtures {

    private static final int BULK_CHUNKS = 1_500;

    private final DataMoveFailureIntegrationTest.MutableClock clock = new DataMoveFailureIntegrationTest.MutableClock();
    private String leaf;
    private Connection holder;

    @AfterEach
    void liftEverything() throws Exception {
        if (holder != null) {
            holder.rollback();
            holder.close();
            holder = null;
        }
        su.createStatement().execute("ALTER SYSTEM RESET autovacuum_naptime");
        su.createStatement().execute("SELECT pg_reload_conf()");
        if (leaf != null) {
            su.createStatement().execute("ALTER TABLE nexus." + leaf + " RESET (autovacuum_enabled, autovacuum_vacuum_threshold, "
                + "autovacuum_vacuum_scale_factor, autovacuum_vacuum_cost_delay, autovacuum_vacuum_cost_limit)");
            leaf = null;
        }
    }

    // ── the scenario's fixtures ──────────────────────────────────────────────────────────────────────────────

    /** Writes and deletes {@link #BULK_CHUNKS} chunks of one tenant (dead tuples in one leaf), and returns the leaf's name. */
    private String deadTuplesInOneLeaf(String tag) throws Exception {
        String tenant = "p33c-" + tag + "-bulk";
        tenantsUsed.add(tenant);
        String collection = StampMoveSeeds.collection(tenant, 0);
        PgContainerHelper.insertCollection(ctx(), tenant, collection, BGE);
        List<String> hashes = new ArrayList<>();
        List<String> texts = new ArrayList<>();
        List<float[]> vectors = new ArrayList<>();
        List<Map<String, Object>> metas = new ArrayList<>();
        for (int i = 0; i < BULK_CHUNKS; i++) {
            byte[] h = java.security.MessageDigest.getInstance("SHA-256").digest(("av-" + tag + "-" + i).getBytes());
            hashes.add(HexFormat.of().formatHex(h));
            texts.add("text " + i);
            float[] v = new float[768];
            java.util.Arrays.fill(v, 0.125f);
            v[i % 768] += 0.01f * (1 + i / 768);
            vectors.add(v);
            metas.add(Map.of());
        }
        PgContainerHelper.insertChunks(ctx(), tenant, collection, hashes, texts, vectors, metas);
        // the leaf's autovacuum is off from here to the crawl, or it would start on the deletes and finish before the test is ready
        String name = bare(ctx().fetchOne("SELECT DISTINCT tableoid::regclass::text FROM nexus.chunks WHERE tenant_id = ?", tenant).get(0, String.class));
        su.createStatement().execute("ALTER TABLE nexus." + name + " SET (autovacuum_enabled = false)");
        ctx().deleteFrom(DSL.table(DSL.name("nexus", "chunks"))).where(DSL.field(DSL.name("tenant_id"), String.class).eq(tenant)).execute();
        return name;
    }

    /** The leaf's autovacuum on and crawling; returns the pid of the worker once it holds the leaf (fails the test when none does within two minutes). */
    private int crawlingAutovacuumOn(String name) throws Exception {
        su.createStatement().execute("ALTER SYSTEM SET autovacuum_naptime = 1");
        su.createStatement().execute("SELECT pg_reload_conf()");
        su.createStatement().execute("ALTER TABLE nexus." + name + " SET (autovacuum_enabled = true, autovacuum_vacuum_threshold = 0, "
            + "autovacuum_vacuum_scale_factor = 0, autovacuum_vacuum_cost_delay = 100, autovacuum_vacuum_cost_limit = 1)");
        long end = System.nanoTime() + Duration.ofMinutes(2).toNanos();
        while (System.nanoTime() < end) {
            var found = ctx().fetchOne("SELECT l.pid FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid "
                + "WHERE l.relation = ?::regclass AND l.granted AND a.backend_type = 'autovacuum worker'", "nexus." + name);
            if (found != null) {
                return found.get(0, Integer.class);
            }
            Thread.sleep(250);
        }
        throw new AssertionError("no autovacuum worker held nexus." + name + " within two minutes: the crawl could not be made");
    }

    private DataMoveWorker productionWorkerOnClock() throws Exception {
        return worker(installed(), 0, new DataMoveFailureHandler(adminConnection, WORKER_NAME, clock, Duration.ofMillis(50)),
            new VerifyingFinisher(), true, clock);
    }

    private int retries(String label) {
        return ctx().select(DSL.field(DSL.name("transient_retries"), Integer.class)).from(table("nexus", "data_moves"))
            .where(LABEL.eq(label)).fetchOne(0, Integer.class);
    }

    private void cycle(DataMoveWorker w, String label) {
        clock.advance(MoveRetryPolicy.backoff(retries(label)).plusSeconds(1));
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
        leaf = deadTuplesInOneLeaf("av");
        int pid = crawlingAutovacuumOn(leaf);
        var w = productionWorkerOnClock();

        List<String> events = events(() -> {
            w.runCycle();
            for (int i = 0; i < 4; i++) {
                cycle(w, CHUNKS_SWAP);   // five attempts: two more than the three that used to page
            }
        });

        assertThat(completedAt(CHUNKS_SWAP)).as("the autovacuum still holds the leaf: the swap has not completed").isNull();
        assertThat(retries(CHUNKS_SWAP)).as("each attempt is a transient with its backoff").isEqualTo(5);
        assertThat(count(events, "data_move_needs_operator")).as("five lock timeouts behind autovacuum alone: no page").isZero();
        assertThat(w.states().state(CHUNKS_SWAP).orElseThrow().needsOperator()).isFalse();
        assertThat(count(events, "data_move_blocked_by_autovacuum")).as("every attempt says who held the leaf").isEqualTo(5);
        assertThat(events).anyMatch(e -> e.contains("event=data_move_blocked_by_autovacuum label=\"" + CHUNKS_SWAP + "\" step=on_complete pids=\"" + pid + "\"")
            && e.contains(leaf));

        // lift the crawl: the superuser's request for a conflicting lock waits deadlock_timeout, and PostgreSQL cancels the autovacuum that blocks it
        su.createStatement().execute("ALTER TABLE nexus." + leaf + " SET (autovacuum_enabled = false)");
        assertThat(ctx().fetchCount(DSL.table(DSL.name("pg_catalog", "pg_stat_activity")),
            DSL.field(DSL.name("pid"), Integer.class).eq(pid))).as("the autovacuum worker is gone").isZero();
        cycle(w, CHUNKS_SWAP);

        assertThat(completedAt(CHUNKS_SWAP)).as("the swap completes on the next attempt").isNotNull();
        assertThat(w.states().state(CHUNKS_SWAP).map(MoveStates.State::needsOperator).orElse(false)).isFalse();
    }

    @Test
    void aClientTransactionHoldingTheLeaf_stillCountsAndLatchesAtThree() throws Exception {
        seed("avc");
        registerSwaps();
        leaf = chunkLeaves().get(0);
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
