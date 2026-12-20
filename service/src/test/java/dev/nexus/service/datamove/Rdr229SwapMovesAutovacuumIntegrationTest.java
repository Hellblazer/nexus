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
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * swap-autovacuum (Sam's ruling 2026-12-14), the 6e failure on a real server: the chunks swap's {@code on_complete} times out on its 700 ms lock bound behind
 * an AUTOVACUUM of a {@code nexus.chunks} leaf, which holds SHARE UPDATE EXCLUSIVE for as long as the leaf takes. PostgreSQL never cancels the autovacuum for
 * it (the bound is below {@code deadlock_timeout}), so before this change three attempts sent the move to needs-an-operator.
 *
 * <p><b>How the autovacuum is made to hold a leaf.</b> The server runs {@code autovacuum_naptime=1}. A tenant's 1500 chunks are written into their leaf and
 * deleted (dead tuples) while every leaf's autovacuum is off, and then every leaf is given {@code autovacuum_vacuum_threshold=0},
 * {@code autovacuum_vacuum_scale_factor=0}, {@code autovacuum_vacuum_cost_delay=100} and {@code autovacuum_vacuum_cost_limit=1} and switched on: only the leaf with
 * dead tuples qualifies, its worker is launched on the next nap and sleeps after nearly every page, so it keeps the leaf for minutes. The test waits until
 * {@code pg_locks} shows an autovacuum worker holding a leaf. It runs as the engine's NON-superuser role (the swap's own session); the test's superuser sets up and
 * lifts. The crawl is lifted by switching the leaves' autovacuum off from the superuser: that ALTER TABLE asks for SHARE UPDATE EXCLUSIVE, waits
 * {@code deadlock_timeout} and PostgreSQL cancels the autovacuum that blocks it.
 *
 * <p>The retry cadence of an autovacuum-only failure is 60 s ({@link MoveRetryPolicy#AUTOVACUUM_RETRY}), read from the row; the test's clock steps it.
 */
class Rdr229SwapMovesAutovacuumIntegrationTest extends Rdr229SwapMovesFixtures {

    private static final int BULK_CHUNKS = 1_500;

    private final DataMoveFailureIntegrationTest.MutableClock clock = new DataMoveFailureIntegrationTest.MutableClock();
    private static final List<String> CRAWL_OPTIONS = List.of("autovacuum_enabled", "autovacuum_vacuum_threshold", "autovacuum_vacuum_scale_factor",
        "autovacuum_vacuum_cost_delay", "autovacuum_vacuum_cost_limit");
    private boolean leavesTuned;
    private Connection holder;

    @AfterEach
    void liftEverything() throws Exception {
        if (holder != null) {
            holder.rollback();
            holder.close();
            holder = null;
        }
        AutovacuumTestSupport.alterSystemReset(su, "autovacuum_naptime");
        if (leavesTuned) {
            for (String leaf : chunkLeaves()) {
                PgContainerHelper.resetTableStorageParams(su, table("nexus", leaf), CRAWL_OPTIONS.toArray(String[]::new));
            }
            leavesTuned = false;
        }
    }

    // ── the scenario's fixtures ──────────────────────────────────────────────────────────────────────────────

    private void setLeaves(Map<String, String> options) throws Exception {
        leavesTuned = true;
        for (String leaf : chunkLeaves()) {
            PgContainerHelper.setTableStorageParams(su, table("nexus", leaf), options);
        }
    }

    /**
     * Writes and deletes {@link #BULK_CHUNKS} chunks of one tenant: dead tuples in that tenant's leaf, whose autovacuum is off until {@link #crawlingAutovacuum}.
     * Returns the leaf: the one the server's statistics count dead tuples in (polled, as the statistics reach the view a moment after the delete).
     */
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
        setLeaves(Map.of("autovacuum_enabled", "false"));
        ctx().deleteFrom(DSL.table(DSL.name("nexus", "chunks"))).where(DSL.field(DSL.name("tenant_id"), String.class).eq(tenant)).execute();
        var dead = DSL.field(DSL.name("n_dead_tup"), Long.class);
        long end = System.nanoTime() + Duration.ofSeconds(30).toNanos();
        while (System.nanoTime() < end) {
            var leaf = ctx().select(DSL.field(DSL.name("relname"), String.class)).from(DSL.table(DSL.name("pg_catalog", "pg_stat_all_tables")))
                .where(DSL.field(DSL.name("schemaname"), String.class).eq("nexus")).and(DSL.field(DSL.name("relname"), String.class).in(chunkLeaves()))
                .and(dead.gt(0L)).orderBy(dead.desc()).fetchAny(0, String.class);
            if (leaf != null) {
                return leaf;
            }
            Thread.sleep(250);
        }
        throw new AssertionError("the server counted no dead tuples in any leaf after the delete");
    }

    private record Crawl(int pid, String relation) { }

    /** {@code leaf}'s autovacuum on and crawling (the other leaves have nothing to vacuum); returns the worker's pid once it holds the leaf (fails the test when none does within two minutes). */
    private Crawl crawlingAutovacuum(String leaf) throws Exception {
        AutovacuumTestSupport.alterSystemSet(su, "autovacuum_naptime", 1);
        var options = new LinkedHashMap<String, String>();
        options.put("autovacuum_enabled", "true");
        options.put("autovacuum_vacuum_threshold", "0");
        options.put("autovacuum_vacuum_scale_factor", "0");
        options.put("autovacuum_vacuum_cost_delay", "100");
        options.put("autovacuum_vacuum_cost_limit", "1");
        setLeaves(options);
        long end = System.nanoTime() + Duration.ofMinutes(2).toNanos();
        while (System.nanoTime() < end) {
            var pids = autovacuumPidsOn(leaf);
            if (!pids.isEmpty()) {
                return new Crawl(pids.iterator().next(), leaf);
            }
            Thread.sleep(250);
        }
        throw new AssertionError("no autovacuum worker held nexus." + leaf + " within two minutes: the crawl could not be made");
    }

    /** The pids of the autovacuum workers that hold a granted lock on {@code leaf} now. */
    private java.util.Set<Integer> autovacuumPidsOn(String leaf) {
        var l = DSL.table(DSL.name("pg_catalog", "pg_locks")).as("l");
        var a = DSL.table(DSL.name("pg_catalog", "pg_stat_activity")).as("a");
        var c = DSL.table(DSL.name("pg_catalog", "pg_class")).as("c");
        var pid = DSL.field(DSL.name("l", "pid"), Integer.class);
        return new java.util.TreeSet<>(ctx().select(pid).from(l)
            .join(a).on(DSL.field(DSL.name("a", "pid")).eq(DSL.field(DSL.name("l", "pid"))))
            .join(c).on(DSL.field(DSL.name("c", "oid")).eq(DSL.field(DSL.name("l", "relation"))))
            .where(DSL.field(DSL.name("l", "granted"), Boolean.class).isTrue())
            .and(DSL.field(DSL.name("a", "backend_type"), String.class).eq("autovacuum worker"))
            .and(DSL.field(DSL.name("c", "relname"), String.class).eq(leaf)).fetch(pid));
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
        Crawl crawl = crawlingAutovacuum(deadTuplesInOneLeaf("av"));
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
        setLeaves(Map.of("autovacuum_enabled", "false"));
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
